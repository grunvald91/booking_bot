"""Offline Reacher contract tests; no DNS, SMTP or real email addresses."""
import asyncio
import copy
import json

import httpx
import pytest

from web.api.routes.mail_email_verification import classify, verify_email

EMAIL = "test@example.org"
SAFE = {
    "input": EMAIL, "is_reachable": "safe",
    "smtp": {"can_connect_smtp": True, "is_deliverable": True,
             "is_catch_all": False, "has_full_inbox": False, "is_disabled": False},
    "mx": {"accepts_mail": True}, "syntax": {"is_valid_syntax": True},
    "misc": {"is_disposable": False, "is_role_account": True},
}


@pytest.mark.parametrize("status", ["invalid", "risky", "unknown"])
def test_provider_non_safe(status):
    assert classify(EMAIL, {**SAFE, "is_reachable": status}).status == status


def test_safe_requires_complete_consistent_evidence():
    assert classify(EMAIL, SAFE).status == "safe"
    assert classify(EMAIL, {**SAFE, "input": "other@example.org"}).status == "unknown"
    assert classify(EMAIL, {**SAFE, "smtp": {}}).status == "unknown"
    assert classify(EMAIL, []).status == "unknown"
    assert classify(EMAIL, {**SAFE, "is_reachable": []}).status == "unknown"
    data = copy.deepcopy(SAFE)
    data["smtp"]["is_deliverable"] = False
    assert classify(EMAIL, data).status == "unknown"


@pytest.mark.parametrize("flag", ["is_catch_all", "has_full_inbox", "is_disabled"])
def test_mailbox_risk(flag):
    data = copy.deepcopy(SAFE)
    data["smtp"][flag] = True
    assert classify(EMAIL, data).status == "risky"


def test_disposable_is_risky():
    data = copy.deepcopy(SAFE)
    data["misc"]["is_disposable"] = True
    assert classify(EMAIL, data).status == "risky"


def test_disabled_never_contacts_service(monkeypatch):
    monkeypatch.delenv("SERVGO_MAIL_REACHER_ENABLED", raising=False)
    def handler(request):
        pytest.fail("disabled verifier made an HTTP request")
    result = asyncio.run(verify_email(EMAIL, transport=httpx.MockTransport(handler)))
    assert result.reason == "disabled"


def test_local_request_contract(monkeypatch):
    monkeypatch.setenv("SERVGO_MAIL_REACHER_ENABLED", "1")
    monkeypatch.setenv("SERVGO_MAIL_REACHER_PORT", "18080")
    def handler(request):
        assert str(request.url) == "http://127.0.0.1:18080/v1/check_email"
        assert request.method == "POST"
        assert json.loads(request.content) == {"to_email": EMAIL, "check_gravatar": False}
        return httpx.Response(200, json=SAFE)
    assert asyncio.run(verify_email(EMAIL, transport=httpx.MockTransport(handler))).status == "safe"


@pytest.mark.parametrize("code", [302, 429, 500])
def test_http_failure_is_not_invalid(monkeypatch, code):
    monkeypatch.setenv("SERVGO_MAIL_REACHER_ENABLED", "1")
    monkeypatch.setenv("SERVGO_MAIL_REACHER_PORT", "8080")
    def handler(request):
        return httpx.Response(code, headers={"location": "https://example.org/"})
    assert asyncio.run(verify_email(EMAIL, transport=httpx.MockTransport(handler))).status == "unknown"


def test_timeout_and_bad_json(monkeypatch):
    monkeypatch.setenv("SERVGO_MAIL_REACHER_ENABLED", "1")
    monkeypatch.setenv("SERVGO_MAIL_REACHER_PORT", "8080")
    def timeout(request):
        raise httpx.ReadTimeout("timeout", request=request)
    def bad_json(request):
        return httpx.Response(200, text="not json")
    for handler in (timeout, bad_json):
        assert asyncio.run(verify_email(EMAIL, transport=httpx.MockTransport(handler))).status == "unknown"


def test_invalid_configuration_and_input(monkeypatch):
    monkeypatch.setenv("SERVGO_MAIL_REACHER_ENABLED", "1")
    monkeypatch.setenv("SERVGO_MAIL_REACHER_PORT", "invalid")
    def handler(request):
        pytest.fail("invalid configuration or input made an HTTP request")
    transport = httpx.MockTransport(handler)
    assert asyncio.run(verify_email(EMAIL, transport=transport)).reason == "invalid_configuration"
    assert asyncio.run(verify_email("bad\n@example.org", transport=transport)).status == "invalid"
