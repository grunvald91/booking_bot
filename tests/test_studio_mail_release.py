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


def test_release_verifies_routes_key_and_source(server, monkeypatch):
    root, _, candidate, calls = server
    methods = {
        "/owner-mail/internal/studio/status": "get",
        "/owner-mail/api/campaigns/internal/studio/campaigns": "get",
        "/owner-mail/api/campaigns/internal/studio/campaign-context": "get",
        "/owner-mail/api/company-search/internal/studio/resume-preview": "get",
        "/owner-mail/api/company-search/internal/studio/resume": "post",
        "/owner-mail/api/company-search/internal/studio/auto-plan": ("get", "post"),
    }

    def urlopen(req, **kwargs):
        parts = urlsplit(req.full_url)
        if parts.path == "/health":
            return response({"status": "ok"})
        if parts.path == "/openapi.json":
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
