import base64
import io
import json
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

from scripts import release_studio_mail as release
from scripts.release_yandex_mail import blob_sha


def test_main_push_filter_matches_release_files():
    workflow = Path(release.WORKFLOW).read_text()
    paths = {line.strip().removeprefix("- '").removesuffix("'")
             for line in workflow.splitlines() if line.strip().startswith("- '")}
    assert paths == set(release.MAIL_PATHS) | {release.WORKFLOW, release.SCRIPT}
    assert "branches: [main]" in workflow
    assert "github.event_name == 'push' || inputs.apply" in workflow


@pytest.fixture
def server(tmp_path, monkeypatch):
    original = b"value = 'old'\n"
    candidate = b"value = 'new'\n"
    files = {}
    for filename in release.MAIL_PATHS:
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(original)
        files[filename] = {
            "source": base64.b64encode(candidate).decode(),
            "known_blobs": [blob_sha(original)],
        }
    payload = {"root": str(tmp_path), "revision": "a" * 40, "service": release.SERVICE,
               "apply": True, "files": files}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    calls = []

    def systemctl(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="42\n")

    monkeypatch.setattr(subprocess, "run", systemctl)
    return tmp_path, original, candidate, calls


def test_preflight_refuses_drift_before_copying_or_restarting(server, monkeypatch):
    root, original, _, calls = server
    (root / release.MAIL_PATHS[-1]).write_bytes(b"unreviewed customization")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: response({"status": "ok"}))
    with pytest.raises(RuntimeError, match="differs from reviewed Git history"):
        release.remote_rollout()
    assert (root / release.MAIL_PATHS[0]).read_bytes() == original
    assert not any("restart" in command for command in calls)


def test_production_route_failure_restores_all_source_files(server, monkeypatch):
    root, original, candidate, calls = server

    def urlopen(req, **kwargs):
        if req.full_url.endswith("/openapi.json"):
            assert (root / release.MAIL_PATHS[0]).read_bytes() == candidate
            return response({"paths": {}})
        return response({"status": "ok"})

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    with pytest.raises(RuntimeError, match="Mail route missing"):
        release.remote_rollout()
    assert all((root / path).read_bytes() == original for path in release.MAIL_PATHS)
    assert sum("restart" in command for command in calls) == 2


def response(data):
    body = io.BytesIO(json.dumps(data).encode())
    body.status = 200
    return body


@pytest.mark.parametrize("initial_openapi_failures", [[], [0, 503, 504]])
def test_release_verifies_routes_key_and_source(server, monkeypatch, initial_openapi_failures):
    root, _, candidate, calls = server
    methods = {
        "/owner-mail/internal/studio/status": "get",
        "/owner-mail/api/campaigns/internal/studio/campaigns": "get",
        "/owner-mail/api/campaigns/internal/studio/campaign-context": "get",
        "/owner-mail/api/company-search/internal/studio/resume-preview": "get",
        "/owner-mail/api/company-search/internal/studio/resume": "post",
        "/owner-mail/api/company-search/internal/studio/auto-plan": ("get", "post"),
    }

    pending = list(initial_openapi_failures)
    observed = []
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    def urlopen(req, **kwargs):
        parts = urlsplit(req.full_url)
        if parts.path == "/health":
            return response({"status": "ok"})
        if parts.path == "/openapi.json":
            observed.append(kwargs["timeout"])
            if pending:
                code = pending.pop(0)
                if code == 0:
                    raise TimeoutError("simulated first schema generation timeout")
                raise HTTPError(req.full_url, code, "temporary", {}, None)
            return response({"paths": {path: {item: {} for item in ((method,) if isinstance(method, str) else method)} for path, method in methods.items()}})
        if "X-studio-key" not in req.headers:
            raise HTTPError(req.full_url, 403, "Forbidden", {}, None)
        assert req.headers["X-studio-key"] == "mock-key"
        return response({"allowed": False} if parts.query == "user_id=0" else {"campaigns": []})

    read_bytes = Path.read_bytes

    def read(path):
        if path == Path("/proc/42/environ"):
            return b"STUDIO_INTERNAL_KEY=mock-key\0SERVGO_MAIL_OWNER_USER_ID=7\0"
        return read_bytes(path)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setattr(Path, "read_bytes", read)
    release.remote_rollout()
    assert all((root / path).read_bytes() == candidate for path in release.MAIL_PATHS)
    assert sum("restart" in command for command in calls) == 1
    assert observed == [20] * (len(initial_openapi_failures) + 1)


@pytest.mark.parametrize("status,expected_attempts", [(503, 6), (500, 6), (404, 1), (403, 1)])
def test_release_rolls_back_if_openapi_never_becomes_available(server, monkeypatch, status, expected_attempts):
    root, original, candidate, calls = server
    attempts = []
    configure = []
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    def urlopen(req, **kwargs):
        if req.full_url.endswith("/openapi.json"):
            assert (root / release.MAIL_PATHS[0]).read_bytes() == candidate
            attempts.append(kwargs["timeout"])
            raise HTTPError(req.full_url, status, "unavailable", {}, None)
        return response({"status": "ok"})

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    with pytest.raises(RuntimeError, match=f"OpenAPI unavailable \\(status={status}\\)"):
        release.remote_rollout(configure.append)
    assert attempts == [20] * expected_attempts
    assert configure == [False]
    assert all((root / path).read_bytes() == original for path in release.MAIL_PATHS)
    assert sum("restart" in command for command in calls) == 2


@pytest.fixture
def worker_handoff(tmp_path, monkeypatch):
    from types import SimpleNamespace
    handoff = tmp_path / "studio.env"
    handoff.write_text("test data must not be read by release")
    handoff.chmod(0o600)
    dropin = tmp_path / "worker.service.d" / "99-servgo-studio-internal.conf"
    commands = []
    state = {"api_has_source": True, "worker_has_source": False, "fail_restart": False}
    original_lstat = Path.lstat
    original_read = Path.read_bytes

    def root_lstat(path):
        actual = original_lstat(path)
        if path in (handoff, dropin):
            return SimpleNamespace(st_mode=actual.st_mode, st_uid=0)
        return actual

    def read(path):
        if path == handoff:
            pytest.fail("Release must never read the secret source contents")
        return original_read(path)

    def systemctl(args, **kwargs):
        commands.append(args)
        code, stdout = 0, ""
        if args[1] == "show":
            assert args[2:4] == ("--property=EnvironmentFiles", "--value")
            has_source = state["api_has_source"] if args[-1] == "booking-web-api.service" else state["worker_has_source"]
            stdout = str(handoff) + " (ignore_errors=no)" if has_source else ""
        elif args[1] == "daemon-reload":
            state["worker_has_source"] = dropin.is_file()
        elif args[1] == "restart":
            assert args[-1] == "servgo-mail-worker.service"
            if state["fail_restart"]:
                state["fail_restart"] = False
                code = 1
        return subprocess.CompletedProcess(args, code, stdout=stdout)

    monkeypatch.setattr(Path, "lstat", root_lstat)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(subprocess, "run", systemctl)
    return handoff, dropin, commands, state


def apply_worker_handoff(fixture, apply=True):
    handoff, dropin, _, _ = fixture
    release.remote_worker_handoff(apply, handoff_path=str(handoff), dropin_path=str(dropin))


def test_worker_handoff_preflight_does_not_change_config(worker_handoff):
    _, dropin, commands, _ = worker_handoff
    apply_worker_handoff(worker_handoff, False)
    assert not dropin.exists()
    assert not any(args[1] in ("restart", "daemon-reload") for args in commands)


def test_worker_handoff_reuses_existing_source_and_excludes_signing_key(worker_handoff):
    handoff, dropin, commands, state = worker_handoff
    apply_worker_handoff(worker_handoff)
    assert dropin.read_text() == (
        "[Service]\nEnvironmentFile=" + str(handoff) + "\nUnsetEnvironment=STUDIO_SSO_SECRET\n")
    assert state["worker_has_source"]
    assert sum(args[1] == "restart" for args in commands) == 1
    apply_worker_handoff(worker_handoff)
    assert sum(args[1] == "restart" for args in commands) == 1


def test_worker_handoff_refuses_unverified_source(worker_handoff):
    _, dropin, commands, state = worker_handoff
    state["api_has_source"] = False
    with pytest.raises(RuntimeError, match="does not use the expected Studio handoff"):
        apply_worker_handoff(worker_handoff)
    assert not dropin.exists()
    assert not any(args[1] == "restart" for args in commands)


def test_worker_handoff_refuses_unexpected_dropin(worker_handoff):
    _, dropin, commands, _ = worker_handoff
    dropin.parent.mkdir()
    dropin.write_text("unreviewed configuration")
    with pytest.raises(RuntimeError, match="differs from reviewed configuration"):
        apply_worker_handoff(worker_handoff)
    assert dropin.read_text() == "unreviewed configuration"
    assert not any(args[1] == "restart" for args in commands)


def test_worker_handoff_refuses_insecure_source(worker_handoff):
    handoff, dropin, commands, _ = worker_handoff
    handoff.chmod(0o644)
    with pytest.raises(RuntimeError, match="root-only regular file"):
        apply_worker_handoff(worker_handoff)
    assert not dropin.exists()
    assert not any(args[1] == "restart" for args in commands)


def test_worker_handoff_rolls_back_on_restart_failure(worker_handoff):
    _, dropin, commands, state = worker_handoff
    state["fail_restart"] = True
    with pytest.raises(RuntimeError, match="service check failed: restart"):
        apply_worker_handoff(worker_handoff)
    assert not dropin.exists()
    assert not state["worker_has_source"]
    assert sum(args[1] == "restart" for args in commands) == 2
