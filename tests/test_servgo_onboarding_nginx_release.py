from scripts.ops.servgo_onboarding_nginx_release import candidate, ANCHOR, SNIPPET
import pytest


def config():
    return "server { server_name servgo.ru; }\nserver { server_name servgo.ru;\n" + ANCHOR + " }\n}"


def test_narrow_route_and_idempotency():
    updated = candidate(config())
    assert updated.count(SNIPPET) == 1
    assert candidate(updated) == updated
    assert "location = /api/landing/connect-request" in SNIPPET
    assert '$args != "onboarding=submit"' in SNIPPET
    assert '$http_origin != "https://servgo.ru"' in SNIPPET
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
