"""Safety tests for the production Studio canonical-entry hot patch."""
import ast

import pytest

from scripts import deploy_studio_canonical_sso as deploy
from scripts.deploy_studio_canonical_sso import patch, _canonical_constant
from pathlib import Path


BASE = '''CANONICAL_STUDIO_URL = "https://servgo.ru"
STUDIO_URL = "https://growth.servgo.ru"

def studio_public_url() -> str:
    """Existing signed ticket route."""
    enabled = os.getenv("SERVGO_GROWTH_GATEWAY_ENABLED", "").casefold() in {"1", "true", "yes"}
    return CANONICAL_STUDIO_URL if enabled else STUDIO_URL

def unrelated():
    return 42
'''

TARGET = '''CANONICAL_STUDIO_URL = "https://servgo.ru"

def studio_public_url() -> str:
    """Only the canonical ServGo PWA."""
    return CANONICAL_STUDIO_URL

def unrelated():
    return 42
'''


def test_target_source_always_uses_same_origin():
    source = (Path(__file__).resolve().parents[1] / "web/api/routes/studio_sso.py").read_text()
    assert _canonical_constant(source)
    tree = ast.parse(source)
    method = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "studio_public_url")
    assert len(method.body) == 2
    assert isinstance(method.body[-1], ast.Return)
    assert ast.unparse(method.body[-1].value) == "CANONICAL_STUDIO_URL"
    assert "SERVGO_GROWTH_GATEWAY_ENABLED" not in ast.get_source_segment(source, method)
    assert "https://servgo.ru/studio/sso" not in source  # constructed from constant, not hard-coded ticket


def test_reviewed_live_function_is_patched_without_touching_unrelated_code():
    revised, changed = patch(BASE, TARGET)
    assert changed
    assert 'def unrelated():\n    return 42' in revised
    assert ast.unparse(ast.parse(revised)).find("return CANONICAL_STUDIO_URL") >= 0
    assert patch(revised, TARGET) == (revised, False)


def test_refuse_unknown_live_routing_or_host():
    with pytest.raises(ValueError):
        patch(BASE.replace("return CANONICAL_STUDIO_URL if enabled else STUDIO_URL",
                           "return request.headers['Host']"), TARGET)
    with pytest.raises(ValueError):
        patch(BASE.replace('CANONICAL_STUDIO_URL = "https://servgo.ru"',
                           'CANONICAL_STUDIO_URL = "https://untrusted.invalid"'), TARGET)
    with pytest.raises(ValueError):
        patch(BASE, TARGET.replace('return CANONICAL_STUDIO_URL', 'return STUDIO_URL'))


def test_refuse_missing_or_multiple_origin_functions():
    with pytest.raises(ValueError):
        patch(BASE.replace('def studio_public_url()', 'def another_name()'), TARGET)
    with pytest.raises(ValueError):
        patch(BASE + '\ndef studio_public_url():\n    return STUDIO_URL\n', TARGET)

def test_api_readiness_retries_until_http_200(monkeypatch):
    values = iter([RuntimeError("connection refused"), "503", "200"])
    calls = []
    def fake_run(_client, _cmd, timeout=60):
        value = next(values)
        calls.append(value)
        if isinstance(value, Exception):
            raise value
        return value
    sleeps = []
    monkeypatch.setattr(deploy, "run", fake_run)
    monkeypatch.setattr(deploy.time, "sleep", lambda delay: sleeps.append(delay))
    deploy.wait_for_api_health(object(), attempts=3, delay_seconds=0.25)
    assert len(calls) == 3
    assert sleeps == [0.25, 0.25]


def test_api_readiness_fails_closed_after_bounded_attempts(monkeypatch):
    monkeypatch.setattr(deploy, "run", lambda *_args, **_kwargs: "503")
    sleeps = []
    monkeypatch.setattr(deploy.time, "sleep", lambda delay: sleeps.append(delay))
    with pytest.raises(RuntimeError, match="did not become healthy"):
        deploy.wait_for_api_health(object(), attempts=3, delay_seconds=0.25)
    assert sleeps == [0.25, 0.25]


def test_account_routes_patch_is_additive_idempotent_and_refuses_drift():
    target = (Path(__file__).resolve().parents[1] / "web/api/routes/studio_sso.py").read_text()
    tree = ast.parse(target)
    lines = target.splitlines(keepends=True)
    nodes = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
             and n.name in deploy.ACCOUNT_ROUTES]
    assert len(nodes) == 2
    for node in reversed(nodes):
        del lines[node.decorator_list[0].lineno - 1:node.end_lineno]
    old = "".join(lines)
    patched, changed = patch(old, target)
    assert changed
    assert ast.dump(ast.parse(patched)) == ast.dump(tree)
    assert patch(patched, target) == (patched, False)
    with pytest.raises(ValueError):
        patch(old + "\ndef unexpected():\n    return 42\n", target)
    with pytest.raises(ValueError):
        patch(patched.replace('role="account"', 'role="owner"'), target)


def test_account_routes_probe_refuses_missing_or_unprotected_endpoints(monkeypatch):
    target = (Path(__file__).resolve().parents[1] / "web/api/routes/studio_sso.py").read_text()
    values = iter(["401", "403"])
    monkeypatch.setattr(deploy, "run", lambda *args, **kwargs: next(values))
    deploy.verify_account_routes(object(), target)
    monkeypatch.setattr(deploy, "run", lambda *args, **kwargs: "404")
    with pytest.raises(RuntimeError):
        deploy.verify_account_routes(object(), target)


def test_push_route_patch_preserves_all_existing_definitions():
    target = (Path(__file__).resolve().parents[1] / "web/api/routes/studio_sso.py").read_text()
    tree = ast.parse(target)
    lines = target.splitlines(keepends=True)
    nodes = [n for n in tree.body if getattr(n, "name", "") in ("StudioPushNoticeIn", "studio_pwa_notice")]
    assert len(nodes) == 2
    for node in reversed(nodes):
        start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
        del lines[start-1:node.end_lineno]
    old = "".join(lines)
    patched, changed = patch(old, target)
    assert changed
    assert ast.dump(ast.parse(patched)) == ast.dump(tree)
    assert patch(patched, target) == (patched, False)
    with pytest.raises(ValueError):
        patch(old + "\ndef unknown():\n    return 7\n", target)
    with pytest.raises(ValueError):
        patch(patched.replace('"content_ready":', '"unexpected":'), target)


def test_push_route_probe_is_anonymous_and_requires_403(monkeypatch):
    target = (Path(__file__).resolve().parents[1] / "web/api/routes/studio_sso.py").read_text()
    calls = []
    monkeypatch.setattr(deploy, "run", lambda *a, **k: calls.append(a[1]) or "403")
    deploy.verify_push_route(object(), target)
    assert "/internal/studio/pwa-notice" in calls[0]
    assert "X-Studio-Key" not in calls[0]
    monkeypatch.setattr(deploy, "run", lambda *a, **k: "404")
    with pytest.raises(RuntimeError):
        deploy.verify_push_route(object(), target)
