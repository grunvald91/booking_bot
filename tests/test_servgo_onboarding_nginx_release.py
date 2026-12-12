from scripts.ops.servgo_onboarding_nginx_release import candidate, ANCHOR, SNIPPET, LEGACY_SNIPPET
import pytest


def config():
    return "server { server_name servgo.ru; }\nserver { server_name servgo.ru;\n" + ANCHOR + " }\n}"


def test_narrow_route_and_idempotency():
    updated = candidate(config())
    assert updated.count(SNIPPET) == 1
    assert candidate(updated) == updated
    assert "location = /api/landing/connect-request" in SNIPPET
    assert '^(onboarding=submit|intake=challenge&scope=onboarding)
    assert 'proxy_set_header Cookie "";' in SNIPPET
    assert 'proxy_set_header Authorization "";' in SNIPPET
    assert "proxy_intercept_errors off" in SNIPPET


def test_exact_legacy_upgrade_preserves_unrelated_config():
    legacy = config().replace(ANCHOR, LEGACY_SNIPPET + ANCHOR, 1)
    revised = candidate(legacy)
    assert revised == candidate(config())
    assert candidate(revised) == revised
    with pytest.raises(RuntimeError):
        candidate(legacy.replace("proxy_read_timeout 60s", "proxy_read_timeout 90s"))


@pytest.mark.parametrize("change", [
    lambda text: text.replace(ANCHOR, ""),
    lambda text: text.replace(ANCHOR, "location = /api/landing/connect-request { }\n" + ANCHOR),
    lambda text: text + "\n# SERVGO_ONBOARDING_SUBMIT_BEGIN",
])
def test_unknown_configuration_is_not_overwritten(change):
    with pytest.raises(RuntimeError):
        candidate(change(config()))
 in SNIPPET
    assert '^(POST:onboarding=submit|GET:intake=challenge&scope=onboarding)
    assert 'proxy_set_header Cookie "";' in SNIPPET
    assert 'proxy_set_header Authorization "";' in SNIPPET
    assert "proxy_intercept_errors off" in SNIPPET


@pytest.mark.parametrize("change", [
    lambda text: text.replace(ANCHOR, ""),
    lambda text: text.replace(ANCHOR, "location = /api/landing/connect-request { }\n" + ANCHOR),
    lambda text: text + "\n# SERVGO_ONBOARDING_SUBMIT_BEGIN",
])
def test_unknown_configuration_is_not_overwritten(change):
    with pytest.raises(RuntimeError):
        candidate(change(config()))
 in SNIPPET
    assert '^(POST:https://servgo[.]ru|GET:(https://servgo[.]ru)?)
    assert 'proxy_set_header Cookie "";' in SNIPPET
    assert 'proxy_set_header Authorization "";' in SNIPPET
    assert "proxy_intercept_errors off" in SNIPPET


@pytest.mark.parametrize("change", [
    lambda text: text.replace(ANCHOR, ""),
    lambda text: text.replace(ANCHOR, "location = /api/landing/connect-request { }\n" + ANCHOR),
    lambda text: text + "\n# SERVGO_ONBOARDING_SUBMIT_BEGIN",
])
def test_unknown_configuration_is_not_overwritten(change):
    with pytest.raises(RuntimeError):
        candidate(change(config()))
 in SNIPPET
    assert 'proxy_set_header Cookie "";' in SNIPPET
    assert 'proxy_set_header Authorization "";' in SNIPPET
    assert "proxy_intercept_errors off" in SNIPPET


@pytest.mark.parametrize("change", [
    lambda text: text.replace(ANCHOR, ""),
    lambda text: text.replace(ANCHOR, "location = /api/landing/connect-request { }\n" + ANCHOR),
    lambda text: text + "\n# SERVGO_ONBOARDING_SUBMIT_BEGIN",
])
def test_unknown_configuration_is_not_overwritten(change):
    with pytest.raises(RuntimeError):
        candidate(change(config()))
