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


REQUIRED_METHODS = {
    "/owner-mail/internal/studio/status": ("get",),
    "/owner-mail/api/campaigns/internal/studio/campaigns": ("get",),
    "/owner-mail/api/campaigns/internal/studio/campaign-context": ("get",),
    "/owner-mail/api/company-search/internal/studio/resume-preview": ("get",),
    "/owner-mail/api/company-search/internal/studio/resume": ("post",),
    "/owner-mail/api/company-search/internal/studio/auto-plan": ("get", "post"),
    "/owner-mail/api/company-search/internal/studio/providers": ("get",),
}


def response(data):
    body = io.BytesIO(json.dumps(data).encode())
    body.status = 200
    return body


@pytest.fixture
def server(tmp_path, monkeypatch):
    from types import SimpleNamespace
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
    calls, phases, observed = [], [], []
    state = {"before": [], "after": [], "rollback": [], "worker_verified": True,
             "invocation": "1" * 32, "handoff_created": True, "handoff_changed": True}
    handoff_actions = []

    def phase():
        if not any(args[1] == "restart" for args in calls):
            return "before"
        return "after" if (tmp_path / release.MAIL_PATHS[0]).read_bytes() == candidate else "rollback"

    def systemctl(args, **kwargs):
        calls.append(args)
        if args[0] == "journalctl":
            assert "_SYSTEMD_UNIT=servgo-mail-worker.service" in args
            assert "_SYSTEMD_INVOCATION_ID=" + state["invocation"] in args
            assert "MESSAGE=mail_worker_owner_api=verified" in args
            return subprocess.CompletedProcess(args, 0, stdout="mail_worker_owner_api=verified\n" if state["worker_verified"] else "")
        if args[1] == "show" and "InvocationID" in args:
            return subprocess.CompletedProcess(args, 0, stdout=state["invocation"])
        return subprocess.CompletedProcess(args, 0, stdout="42\n")

    def urlopen(req, **kwargs):
        parts = urlsplit(req.full_url)
        if parts.path == "/health":
            return response({"status": "ok"})
        if parts.path == "/openapi.json":
            current = phase()
            phases.append(current)
            observed.append(kwargs["timeout"])
            if state[current]:
                failure = state[current].pop(0)
                if failure == "missing":
                    return response({"paths": {}})
                if failure == 0:
                    raise TimeoutError("simulated transient timeout")
                raise HTTPError(req.full_url, failure, "unavailable", {}, None)
            return response({"paths": {path: {method: {} for method in methods}
                                      for path, methods in REQUIRED_METHODS.items()
                                      if not (path.endswith("/internal/studio/providers")
                                              and current in state.get("provider_route_absent", ()))}})
        if "X-studio-key" not in req.headers:
            raise HTTPError(req.full_url, 403, "Forbidden", {}, None)
        assert req.headers["X-studio-key"] == "mock-key"
        if parts.path.endswith("/internal/studio/providers"):
            return response({"2gis": True, "exa": True, "yandex": False})
        return response({"allowed": False} if parts.query == "user_id=0" else {"campaigns": []})

    read_bytes = Path.read_bytes

    def read(path):
        if path == Path("/proc/42/environ"):
            return b"STUDIO_INTERNAL_KEY=mock-key\0SERVGO_MAIL_OWNER_USER_ID=7\0"
        return read_bytes(path)

    def configure(action):
        handoff_actions.append(action)
        if action == "apply":
            assert not any(args[1] == "restart" for args in calls)
            return state["handoff_created"], state["handoff_changed"]
        return False, False

    def build_opener(proxy, redirects):
        assert proxy.proxies == {}
        assert redirects.redirect_request(None, None, None, None, None, None) is None
        return SimpleNamespace(open=urlopen)

    monkeypatch.setattr(subprocess, "run", systemctl)
    monkeypatch.setattr("urllib.request.build_opener", build_opener)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return SimpleNamespace(root=tmp_path, original=original, candidate=candidate, calls=calls,
                           phases=phases, observed=observed, state=state,
                           configure=configure, handoff_actions=handoff_actions, payload=payload)


def restarts(server):
    return [args for args in server.calls if args[0:2] == ("systemctl", "restart")]


def test_preflight_refuses_drift_before_copying_or_restarting(server):
    (server.root / release.MAIL_PATHS[-1]).write_bytes(b"unreviewed customization")
    with pytest.raises(RuntimeError, match="differs from reviewed Git history"):
        release.remote_rollout(server.configure)
    assert (server.root / release.MAIL_PATHS[0]).read_bytes() == server.original
    assert not restarts(server)
    assert server.handoff_actions == ["check"]


def test_preflight_refuses_existing_openapi_failure(server):
    server.state["before"] = [503] * 6
    with pytest.raises(RuntimeError, match="OpenAPI unavailable"):
        release.remote_rollout(server.configure)
    assert server.phases == ["before"] * 6
    assert not restarts(server)
    assert server.handoff_actions == ["check"]
    assert all((server.root / path).read_bytes() == server.original for path in release.MAIL_PATHS)


def test_production_route_failure_restores_all_source_files(server):
    server.state["after"] = ["missing"]
    with pytest.raises(RuntimeError, match="Mail route missing"):
        release.remote_rollout(server.configure)
    assert all((server.root / path).read_bytes() == server.original for path in release.MAIL_PATHS)
    assert len(restarts(server)) == 2
    assert server.handoff_actions == ["check", "apply", "rollback"]
    assert server.phases == ["before", "after", "rollback"]


@pytest.mark.parametrize("initial_openapi_failures", [[], [0, 503, 504]])
def test_release_verifies_routes_key_worker_and_source(server, initial_openapi_failures):
    server.state["after"] = list(initial_openapi_failures)
    release.remote_rollout(server.configure)
    assert all((server.root / path).read_bytes() == server.candidate for path in release.MAIL_PATHS)
    assert restarts(server) == [("systemctl", "restart", "booking-web-api.service", "servgo-mail-worker.service")]
    assert server.handoff_actions == ["check", "apply"]
    assert server.phases == ["before"] + ["after"] * (len(initial_openapi_failures) + 1)
    assert server.observed == [20] * len(server.phases)
    assert any(args[0] == "journalctl" for args in server.calls)


@pytest.mark.parametrize("status,expected_attempts", [(503, 6), (500, 6), (404, 1), (403, 1)])
def test_release_rolls_back_if_openapi_never_becomes_available(server, status, expected_attempts):
    server.state["after"] = [status] * expected_attempts
    with pytest.raises(RuntimeError, match=f"OpenAPI unavailable \\(status={status}\\)"):
        release.remote_rollout(server.configure)
    assert server.phases == ["before"] + ["after"] * expected_attempts + ["rollback"]
    assert server.handoff_actions == ["check", "apply", "rollback"]
    assert all((server.root / path).read_bytes() == server.original for path in release.MAIL_PATHS)
    assert len(restarts(server)) == 2


def test_worker_verification_failure_restores_files_and_dropin(server):
    server.state["worker_verified"] = False
    with pytest.raises(RuntimeError, match="Mail worker owner API verification unavailable"):
        release.remote_rollout(server.configure)
    assert server.handoff_actions == ["check", "apply", "rollback"]
    assert server.phases == ["before", "after", "rollback"]
    assert len(restarts(server)) == 2
    assert all((server.root / path).read_bytes() == server.original for path in release.MAIL_PATHS)


def test_rollback_does_not_claim_success_if_api_remains_broken(server, capsys):
    server.state["after"] = ["missing"]
    server.state["rollback"] = [503] * 6
    with pytest.raises(RuntimeError, match="OpenAPI unavailable"):
        release.remote_rollout(server.configure)
    assert "mail_release_rolled_back=yes" not in capsys.readouterr().out
    assert server.phases == ["before", "after"] + ["rollback"] * 6


def test_configuration_only_release_restarts_only_worker(server, monkeypatch):
    for path in release.MAIL_PATHS:
        (server.root / path).write_bytes(server.candidate)
    release.remote_rollout(server.configure)
    assert restarts(server) == [("systemctl", "restart", "servgo-mail-worker.service")]
    assert server.handoff_actions == ["check", "apply"]


def test_preflight_checks_full_api_without_mutations(server, monkeypatch):
    server.payload["apply"] = False
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(server.payload)))
    release.remote_rollout(server.configure)
    assert server.phases == ["before"]
    assert server.handoff_actions == ["check"]
    assert not restarts(server)


@pytest.fixture
def worker_handoff(tmp_path, monkeypatch):
    from types import SimpleNamespace
    handoff = tmp_path / "studio.env"
    handoff.write_text("test data must not be read by release")
    handoff.chmod(0o600)
    dropin = tmp_path / "worker.service.d" / "99-servgo-studio-internal.conf"
    commands = []
    state = {"api_has_source": True, "worker_has_source": False, "fail_reload": False}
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
            if state["fail_reload"]:
                state["fail_reload"] = False
                code = 1
        elif args[1] == "restart":
            pytest.fail("Handoff staging must not restart services")
        return subprocess.CompletedProcess(args, code, stdout=stdout)

    monkeypatch.setattr(Path, "lstat", root_lstat)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(subprocess, "run", systemctl)
    return handoff, dropin, commands, state


def apply_worker_handoff(fixture, action="apply"):
    handoff, dropin, _, _ = fixture
    return release.remote_worker_handoff(action, handoff_path=str(handoff), dropin_path=str(dropin))


def test_worker_handoff_preflight_does_not_change_config(worker_handoff):
    _, dropin, commands, _ = worker_handoff
    apply_worker_handoff(worker_handoff, "check")
    assert not dropin.exists()
    assert not any(args[1] in ("restart", "daemon-reload") for args in commands)


def test_worker_handoff_reuses_existing_source_and_excludes_signing_key(worker_handoff):
    handoff, dropin, commands, state = worker_handoff
    assert apply_worker_handoff(worker_handoff) == (True, True)
    assert dropin.read_text() == (
        "[Service]\nEnvironmentFile=" + str(handoff) + "\nUnsetEnvironment=STUDIO_SSO_SECRET\n")
    assert state["worker_has_source"]
    assert apply_worker_handoff(worker_handoff) == (False, False)
    assert not any(args[1] == "restart" for args in commands)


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


def test_worker_handoff_rolls_back_on_reload_failure(worker_handoff):
    _, dropin, commands, state = worker_handoff
    state["fail_reload"] = True
    with pytest.raises(RuntimeError, match="service check failed: daemon-reload"):
        apply_worker_handoff(worker_handoff)
    assert not dropin.exists()
    assert not state["worker_has_source"]
    assert sum(args[1] == "daemon-reload" for args in commands) == 2


def test_new_push_module_installs_and_rolls_back(server):
    path = server.root / "web/api/routes/mail_pwa_push.py"
    path.unlink()
    server.state["after"] = ["missing"]
    with pytest.raises(RuntimeError, match="Mail route missing"):
        release.remote_rollout(server.configure)
    assert not path.exists()
    assert len(restarts(server)) == 2


def test_new_push_module_installs(server):
    path = server.root / "web/api/routes/mail_pwa_push.py"
    path.unlink()
    release.remote_rollout(server.configure)
    assert path.read_bytes() == server.candidate


@pytest.fixture
def push_config(tmp_path, monkeypatch):
    from types import SimpleNamespace
    config=tmp_path/"push.env"
    dropin=tmp_path/"worker.service.d"/"98-servgo-mail-push.conf"
    common={b"VAPID_PUBLIC_KEY":b"pub",b"VAPID_PRIVATE_KEY":b"priv",
            b"VAPID_SUBJECT":b"subject",b"SERVGO_MAIL_OWNER_USER_ID":b"7"}
    api={**common,b"DATABASE_URL":b"postgresql+asyncpg://test:fake@localhost/db",
         b"SERVGO_MAIL_GATEWAY_ENABLED":b"true"}
    worker=dict(common)
    calls=[]
    read_bytes=Path.read_bytes
    lstat=Path.lstat
    def read(path):
        values=api if path==Path("/proc/42/environ") else worker if path==Path("/proc/43/environ") else None
        if values is not None:
            return b"\0".join(k+b"="+v for k,v in values.items())
        return read_bytes(path)
    def root_lstat(path):
        info=lstat(path)
        if path in (config,dropin):
            return SimpleNamespace(st_uid=0,st_mode=info.st_mode)
        return info
    def systemctl(args,**kwargs):
        calls.append(args)
        result="42" if args[-1]=="booking-web-api.service" else "43" if args[-1]=="servgo-mail-worker.service" else ""
        return subprocess.CompletedProcess(args,0,stdout=result)
    monkeypatch.setattr(Path,"read_bytes",read)
    monkeypatch.setattr(Path,"lstat",root_lstat)
    monkeypatch.setattr(subprocess,"run",systemctl)
    def invoke(action):
        return release.remote_push_worker_config(action,config_path=str(config),dropin_path=str(dropin))
    return SimpleNamespace(config=config,dropin=dropin,api=api,worker=worker,calls=calls,invoke=invoke)


def test_push_config_preflight_and_apply_verify_rollback(push_config,capsys):
    p=push_config
    assert p.invoke("check")== (False,False)
    assert not p.config.exists() and not p.dropin.exists()
    assert p.invoke("apply")== (True,True)
    assert p.config.stat().st_mode & 0o777==0o600
    assert p.dropin.read_text()=="[Service]\nEnvironmentFile="+str(p.config)+"\n"
    with pytest.raises(RuntimeError,match="not loaded"):
        p.invoke("verify")
    p.worker.update(p.api)
    assert p.invoke("verify")== (False,False)
    assert p.invoke("apply")== (False,False)
    assert b"fake" not in capsys.readouterr().out.encode()
    p.invoke("rollback")
    assert not p.config.exists() and not p.dropin.exists()


def test_push_config_refuses_mismatched_runtime(push_config):
    p=push_config
    p.worker[b"DATABASE_URL"]=b"postgresql://different"
    with pytest.raises(RuntimeError,match="differing worker settings"):
        p.invoke("apply")
    assert not p.config.exists()


def test_push_config_refuses_unreviewed_files(push_config):
    p=push_config
    p.config.write_bytes(b"unexpected")
    p.config.chmod(0o600)
    with pytest.raises(RuntimeError,match="Unexpected existing"):
        p.invoke("apply")
    assert p.config.read_bytes()==b"unexpected"


def test_push_config_refuses_unsafe_url(push_config):
    p=push_config
    p.api[b"DATABASE_URL"]=b"postgresql://test\nUNEXPECTED=yes"
    with pytest.raises(RuntimeError,match="Unsupported"):
        p.invoke("apply")
    assert not p.config.exists()


def test_release_rolls_back_push_config_when_worker_not_ready(server):
    actions=[]
    def config(action):
        actions.append(action)
        if action=="verify":
            raise RuntimeError("push not ready")
        return (True,True) if action=="apply" else (False,False)
    with pytest.raises(RuntimeError,match="push not ready"):
        release.remote_rollout(server.configure,config)
    assert actions==["check","apply","verify","rollback"]
    assert all((server.root/path).read_bytes()==server.original for path in release.MAIL_PATHS)


def test_new_provider_route_not_required_on_old_release(server):
    server.state["provider_route_absent"] = ("before", "rollback")
    release.remote_rollout(server.configure)
    assert server.phases == ["before", "after"]


def test_new_provider_route_required_after_release(server):
    server.state["provider_route_absent"] = ("before", "after", "rollback")
    with pytest.raises(RuntimeError, match="Mail route missing: .*providers"):
        release.remote_rollout(server.configure)
    assert server.phases == ["before", "after", "rollback"]
    assert all((server.root / path).read_bytes() == server.original for path in release.MAIL_PATHS)
