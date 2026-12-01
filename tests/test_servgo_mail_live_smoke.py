"""Transport regressions for the fixed-id draft-only smoke; no network or production data."""
import fcntl
import os
from types import SimpleNamespace
import inspect
import shlex

import paramiko
import pytest

from scripts import servgo_mail_live_smoke_20261130 as smoke


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Session:
    def __init__(self, messages, code, error=None):
        self.messages = messages
        self.code = code
        self.error = error
        self.commands = []
        self.keepalive = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def get_transport(self):
        return SimpleNamespace(is_active=lambda: True, set_keepalive=self.keepalive.append)

    def exec_command(self, command, *, timeout):
        self.commands.append((command, timeout))
        session = self

        class Output:
            channel = SimpleNamespace(recv_exit_status=lambda: session.code)

            def __iter__(self):
                yield from session.messages
                if session.error is not None:
                    raise session.error

        return None, Output(), None


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(smoke, "time", clock)
    return clock


def connect_sessions(monkeypatch, *sessions):
    queue = iter(sessions)
    monkeypatch.setattr(smoke, "connect", lambda: next(queue))


@pytest.mark.parametrize("error,code", [(ConnectionResetError(), None),
                                         (paramiko.SSHException(), None), (None, -1)])
def test_resume_same_source_after_ambiguous_transport_loss(monkeypatch, clock, capsys, error, code):
    first = Session(["owner_access=ok\n"], code, error)
    busy = Session(["smoke_observer=busy\n"], 75)
    final = Session(["mail_live_smoke=success\n"], 0)
    connect_sessions(monkeypatch, first, busy, final)
    source = "reviewed fixed-ID observer"
    smoke.observe(source)
    for session in (first, busy, final):
        assert session.keepalive == [30]
        assert session.commands[0][0] == "python3 -c " + shlex.quote(source)
        assert session.closed
    assert clock.now == 30
    assert "smoke_reconnect=1" in capsys.readouterr().out


@pytest.mark.parametrize("messages,code", [(["dependency failure"], 1), ([], 0),
                                             (["mail_live_smoke=success"], 1), ([], 75)])
def test_confirmed_failure_is_not_replayed(monkeypatch, clock, messages, code):
    session = Session(messages, code)
    connect_sessions(monkeypatch, session)
    with pytest.raises(RuntimeError, match="Live Mail smoke"):
        smoke.observe("source")
    assert clock.now == 0
    assert session.closed


def test_transport_reconnect_budget_does_not_cancel_plan(monkeypatch, clock):
    sessions = [Session([], -1) for _ in range(4)]
    connect_sessions(monkeypatch, *sessions)
    with pytest.raises(RuntimeError, match="saved plan was not cancelled"):
        smoke.observe("source")
    assert all(session.closed for session in sessions)
    assert clock.now == 45


def test_busy_observer_respects_ci_observation_budget(monkeypatch, clock):
    session = Session(["smoke_observer=busy"], 75)
    connect_sessions(monkeypatch, session)
    with pytest.raises(RuntimeError, match="Observation budget ended"):
        smoke.observe("source", budget=10)
    assert clock.now == 10


def test_authentication_failure_is_not_retried(monkeypatch, clock):
    def denied():
        raise RuntimeError("Unable to authenticate the pinned production host")
    monkeypatch.setattr(smoke, "connect", denied)
    with pytest.raises(RuntimeError, match="pinned production host"):
        smoke.observe("source")
    assert clock.now == 0


def test_remote_observer_lock_prevents_overlapping_smokes(monkeypatch, tmp_path, capsys):
    lock = tmp_path / "observer.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    original_open = os.open
    original_fstat = os.fstat
    calls = []

    def open_lock(path, flags, mode):
        assert path == "/run/lock/servgo-mail-live-smoke-20261130.lock"
        assert flags & os.O_NOFOLLOW
        return original_open(lock, flags, mode)

    def root_stat(fd):
        info = original_fstat(fd)
        # Keep every stat field intact; pytest also uses fstat for capture.
        fields = list(info)
        fields[4] = 0  # st_uid
        return os.stat_result(fields)

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with monkeypatch.context() as patch:
            patch.setattr(os, "open", open_lock)
            patch.setattr(os, "fstat", root_stat)
            patch.setattr(smoke, "remote_smoke", lambda: calls.append("observe"))
            with pytest.raises(SystemExit) as exc:
                smoke.remote_entry()
            assert exc.value.code == 75
            assert calls == []
            fcntl.flock(fd, fcntl.LOCK_UN)
            smoke.remote_entry()
            smoke.remote_entry()
            assert calls == ["observe", "observe"]
        assert capsys.readouterr().out == "smoke_observer=busy\n"
    finally:
        os.close(fd)


def test_remote_source_is_standalone_and_compiles(monkeypatch):
    sources = []
    monkeypatch.setattr(smoke, "observe", sources.append)
    smoke.main()
    assert len(sources) == 1
    compile(sources[0], "<remote observer>", "exec")
    assert inspect.getsource(smoke.remote_smoke) in sources[0]
    assert inspect.getsource(smoke.remote_entry) in sources[0]


def test_main_trigger_is_scoped_to_smoke_updates():
    import re
    from pathlib import Path

    workflow = Path(".github/workflows/servgo-mail-live-smoke-20261130.yml").read_text()
    release = Path(".github/workflows/servgo-studio-mail-release.yml").read_text()
    push = workflow.split("  push:\n", 1)[1].split("  workflow_run:", 1)[0]
    assert "branches: [main]" in push
    assert set(re.findall(r"^      - '([^']+)'$", push, re.M)) == {
        "scripts/servgo_mail_live_smoke_20261130.py",
        ".github/workflows/servgo-mail-live-smoke-20261130.yml",
    }
    guarded = workflow.split("            push)", 1)[1].split("            workflow_run)", 1)[0]
    release_paths = set(re.findall(r"^      - '([^']+)'$", release, re.M))
    guarded_paths = set(re.findall(r"^                '([^']+)'", guarded, re.M))
    assert guarded_paths == release_paths
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in workflow


@pytest.mark.parametrize("event,changed,expected", [
    ("push", ["scripts/servgo_mail_live_smoke_20261130.py"], "true"),
    ("push", [".github/workflows/servgo-mail-live-smoke-20261130.yml"], "true"),
    ("push", ["scripts/servgo_mail_live_smoke_20261130.py", "web/api/routes/mail_campaign_worker.py"], "false"),
    ("workflow_run", ["scripts/servgo_mail_live_smoke_20261130.py", "web/api/routes/mail_campaign_worker.py"], "true"),
    ("workflow_run", ["web/api/routes/mail_company_search.py"], "true"),
    ("workflow_run", ["docs/other.md"], "false"),
    ("workflow_dispatch", ["docs/other.md"], "true"),
])
def test_main_trigger_scope_executes_against_git_history(tmp_path, event, changed, expected):
    import subprocess
    import textwrap
    from pathlib import Path

    workflow = Path(".github/workflows/servgo-mail-live-smoke-20261130.yml").read_text()
    scope = textwrap.dedent(workflow.split("        id: scope\n", 1)[1]
                            .split("        run: |\n", 1)[1]
                            .split("      - uses:", 1)[0])

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Smoke test")
    git("config", "user.email", "smoke@example.invalid")
    git("commit", "-q", "--allow-empty", "-m", "Before")
    before = git("rev-parse", "HEAD")
    for filename in changed:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("test change")
    git("add", ".")
    git("commit", "-q", "-m", "Reviewed update")
    output = tmp_path / "github-output"
    subprocess.run(["bash", "-e", "-c", scope], cwd=tmp_path, check=True,
                   env={**os.environ, "EVENT": event, "BEFORE": before, "GITHUB_OUTPUT": str(output)})
    assert output.read_text().strip() == "run=" + expected
