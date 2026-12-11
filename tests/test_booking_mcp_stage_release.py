from types import SimpleNamespace
import io
import stat

import pytest

from scripts import release_booking_mcp_stage as stage


def test_apply_is_explicit_owner_dispatch_on_main():
    assert not stage.apply_requested({})
    valid = {"APPLY": "true", "GITHUB_REF": "refs/heads/main",
             "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR": "owner",
             "GITHUB_REPOSITORY_OWNER": "owner"}
    assert stage.apply_requested(valid)
    for key, value in (("GITHUB_REF", "refs/heads/feature"),
                       ("GITHUB_EVENT_NAME", "push"),
                       ("GITHUB_ACTOR", "other"),
                       ("GITHUB_ACTOR", ""), ("APPLY", "TRUE")):
        with pytest.raises(RuntimeError):
            stage.apply_requested({**valid, key: value})


class FakeSftp:
    def __init__(self, desired):
        self.data = {stage.ROOT + "/" + p: desired[p] for p in stage.SHARED}
        self.writes = []

    def lstat(self, path):
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644)

    def open(self, path, mode):
        if mode == "rb":
            return io.BytesIO(self.data[path])
        assert mode == "wx" and path not in self.data
        outer = self

        class Writer(io.BytesIO):
            def close(self):
                outer.data[path] = self.getvalue()
                super().close()

        self.writes.append(path)
        return Writer()

    def chmod(self, path, mode):
        assert mode == 0o600


def test_default_preflight_never_writes_or_starts(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        assert cmd.startswith("python3 -B -c ")
        return "booking_mcp_stage_host_preflight=ok"

    monkeypatch.setattr(stage, "run", run)
    stage.stage(None, sftp, desired, False)
    assert len(calls) == 1 and not sftp.writes


def test_drift_fails_before_remote_commands(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    sftp.data[stage.ROOT + "/" + stage.SHARED[0]] = b"changed"
    monkeypatch.setattr(stage, "run", lambda *a, **k: pytest.fail("unexpected remote command"))
    with pytest.raises(RuntimeError, match="Backend drift"):
        stage.stage(None, sftp, desired, True)
    assert not sftp.writes


@pytest.mark.parametrize("fail", [False, True])
def test_apply_only_reviewed_bundle_and_always_cleanup(monkeypatch, fail):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []
    temp = stage.PREFIX + "Abc123DeFg"

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        if cmd.startswith("python3 -B -c "):
            return "booking_mcp_stage_host_preflight=ok"
        if cmd.startswith("umask "):
            return temp
        if cmd.startswith("python3 -B "):
            assert cmd.endswith(" --apply")
            if fail:
                raise RuntimeError("stage failed")
            return "booking_mcp_stage=installed_not_started"
        assert cmd.startswith(("install -d ", "rm -rf -- "))
        return ""

    monkeypatch.setattr(stage, "run", run)
    if fail:
        with pytest.raises(RuntimeError, match="stage failed"):
            stage.stage(None, sftp, desired, True)
    else:
        stage.stage(None, sftp, desired, True)
    assert set(sftp.writes) == {temp + "/" + p for p in stage.BUNDLE}
    assert calls[-1] == "rm -rf -- " + temp
    assert not any(cmd.startswith(("systemctl start", "systemctl enable")) for cmd in calls)


def test_unexpected_temp_path_is_never_used(monkeypatch):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    calls = []

    def run(client, cmd, timeout=45):
        calls.append(cmd)
        return "booking_mcp_stage_host_preflight=ok" if len(calls) == 1 else "/etc"

    monkeypatch.setattr(stage, "run", run)
    with pytest.raises(RuntimeError, match="Unexpected staging directory"):
        stage.stage(None, sftp, desired, True)
    assert len(calls) == 2 and not sftp.writes


@pytest.mark.parametrize("uid, mode, owner, states, expected", [
    (1000, stat.S_IFREG | 0o600, 0, [], "not_root"),
    (0, None, 0, [], "handoff_missing"),
    (0, stat.S_IFLNK | 0o600, 0, [], "handoff_not_regular"),
    (0, stat.S_IFREG | 0o600, 1000, [], "handoff_not_root_owned"),
    (0, stat.S_IFREG | 0o644, 0, [], "handoff_mode_not_0600"),
    (0, stat.S_IFREG | 0o600, 0, ["active"], "socket_active"),
    (0, stat.S_IFREG | 0o600, 0, ["inactive", "failed"], "service_failed"),
    (0, stat.S_IFREG | 0o600, 0, ["missing", "inactive"], "ok"),
])
def test_remote_probe_emits_only_fixed_codes(monkeypatch, capsys, uid, mode, owner, states, expected):
    import os
    from pathlib import Path
    import subprocess

    def fake_stat(self):
        if mode is None:
            raise FileNotFoundError("sensitive path")
        return SimpleNamespace(st_mode=mode, st_uid=owner)

    responses = iter(states)
    monkeypatch.setattr(os, "geteuid", lambda: uid)
    monkeypatch.setattr(Path, "lstat", fake_stat)
    def systemctl(*args, **kwargs):
        assert args[0][1] == "show"
        state = next(responses)
        load = "not-found" if state == "missing" else "loaded"
        active = "inactive" if state == "missing" else state
        return SimpleNamespace(stdout=f"LoadState={load}\nActiveState={active}\n",
                               stderr="sensitive data", returncode=4 if state == "missing" else 0)

    monkeypatch.setattr(subprocess, "run", systemctl)
    exec(compile(stage.PREFLIGHT, "<probe>", "exec"), {})
    assert capsys.readouterr().out == stage.PREFLIGHT_PREFIX + expected + "\n"


@pytest.mark.parametrize("failure,expected", [
    (PermissionError("sensitive path"), "handoff_stat_failed"),
    (TimeoutError("sensitive path"), "handoff_stat_failed"),
])
def test_stat_failure_is_redacted(monkeypatch, capsys, failure, expected):
    import os
    from pathlib import Path

    def fail(self):
        raise failure

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(Path, "lstat", fail)
    exec(compile(stage.PREFLIGHT, "<probe>", "exec"), {})
    assert capsys.readouterr().out == stage.PREFLIGHT_PREFIX + expected + "\n"


@pytest.mark.parametrize("response, expected", [
    ("booking_mcp_stage_host_preflight=handoff_missing", "handoff_missing"),
    ("booking_mcp_stage_host_preflight=service_failed", "service_failed"),
    ("booking_mcp_stage_host_preflight=ok\nsecret", "invalid_probe_response"),
    ("secret", "invalid_probe_response"),
])
def test_failed_host_probe_blocks_upload_and_redacts(monkeypatch, response, expected):
    desired = {p: b"reviewed" for p in stage.BUNDLE}
    sftp = FakeSftp(desired)
    monkeypatch.setattr(stage, "run", lambda *a, **k: response)
    with pytest.raises(RuntimeError, match="before-stage preflight: " + expected) as caught:
        stage.stage(None, sftp, desired, True)
    assert "secret" not in str(caught.value)
    assert not sftp.writes


def test_remote_transport_failure_is_redacted(monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("sensitive output")
    monkeypatch.setattr(stage, "run", fail)
    with pytest.raises(RuntimeError, match="after-stage preflight: remote_probe_failed") as caught:
        stage.verify_host(None, "after-stage")
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("load, active, rc, expected", [
    ("not-found", "inactive", 0, "missing"),
    ("not-found", "inactive", 4, "missing"),
    ("not-found", "inactive", 1, "query_failed"),
    ("loaded", "inactive", 0, "inactive"),
    ("loaded", "inactive", 1, "query_failed"),
    ("loaded", "active", 0, "active"),
    ("not-found", "active", 0, "active"),
    ("loaded", "failed", 0, "failed"),
    ("loaded", "activating", 0, "activating"),
    ("loaded", "deactivating", 0, "deactivating"),
    ("loaded", "reloading", 0, "reloading"),
    ("masked", "inactive", 0, "load_masked"),
    ("error", "inactive", 0, "load_error"),
    ("bad-setting", "inactive", 0, "load_bad_setting"),
    ("loaded", "unknown", 0, "invalid_state"),
    ("unrecognized", "inactive", 0, "invalid_state"),
])
def test_shared_systemd_classifier(monkeypatch, load, active, rc, expected):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=f"LoadState={load}\nActiveState={active}\n", returncode=rc))
    assert stage.unit_stage_state("servgo-booking-mcp.socket") == expected


@pytest.mark.parametrize("stdout", ["", "LoadState=loaded", "LoadState=loaded\nActiveState=inactive\nActiveState=active", "secret"])
def test_malformed_systemd_output_is_rejected(monkeypatch, stdout):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=stdout, returncode=0))
    assert stage.unit_stage_state("servgo-booking-mcp.socket") == "invalid_state"


def test_systemctl_timeout_is_redacted(monkeypatch):
    import subprocess
    def fail(*a, **k):
        raise subprocess.TimeoutExpired("sensitive", 10)
    monkeypatch.setattr(subprocess, "run", fail)
    assert stage.unit_stage_state("servgo-booking-mcp.socket") == "query_failed"


def test_post_stage_requires_loaded_units(monkeypatch, capsys):
    import os
    from pathlib import Path
    import subprocess
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(Path, "lstat", lambda self: SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout="LoadState=not-found\nActiveState=inactive\n", returncode=4))
    def run(client, command):
        import shlex
        source = shlex.split(command)[-1]
        exec(compile(source, "<probe>", "exec"), {})
        return capsys.readouterr().out.strip()
    monkeypatch.setattr(stage, "run", run)
    stage.verify_host(None, "before-stage")
    with pytest.raises(RuntimeError, match="after-stage preflight: socket_missing"):
        stage.verify_host(None, "after-stage")
