"""Retirement is enforced at the HTTP boundary, not just in the old UI."""
import os
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

os.environ.setdefault("BOT_TOKEN", "123:test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from webapp import server


@pytest.mark.asyncio
async def test_retired_ui_and_api_over_http():
    blocked = AsyncMock(side_effect=AssertionError("retired handler called"))
    with patch.object(server, "init_shared_auth_tables"), \
         patch.object(server, "api_client_cancel_booking", blocked), \
         patch.object(server, "api_admin_create_booking", blocked):
        app = server.create_webapp()
        registered = {route.resource.canonical for route in app.router.routes()}
        assert not any(path == prefix or path.startswith(prefix + "/")
                       for path in registered for prefix in server._LEGACY_API_PREFIXES)
        assert not set(server._LEGACY_UI_REDIRECTS).intersection(registered)
        assert "/api/media/{file_id}" in registered
        async with TestClient(TestServer(app)) as client:
            for path, target in [
                ("/calendar", "/admin/schedule"),
                ("/schedule?role=master", "/master?role=master"),
                ("/analytics", "/admin/analytics"),
                ("/login", "/login"),
                ("/book?business_id=7&service=3", "/book/7?business_id=7&service=3"),
                ("/book", "/"),
                ("/book?business_id=../login", "/?business_id=../login"),
            ]:
                response = await client.get(path, allow_redirects=False)
                assert response.status == 302, path
                assert response.headers["Location"] == "https://servgo.ru" + target
            for method, path in [
                ("POST", "/api/client/booking/1/cancel"),
                ("POST", "/api/legacy/client/booking/1/cancel"),
                ("POST", "/api/admin/booking"),
                ("POST", "/api/booking/1/status"),
                ("GET", "/api/calendar"),
                ("GET", "/api/analytics/data"),
                ("GET", "/api/client/photo?file_id=anything"),
                ("GET", "/static/js/calendar.js"),
            ]:
                response = await client.request(method, path, headers={"X-Telegram-Init-Data": "anything"})
                assert response.status == 410, path
            blocked.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/", "/beauty", "/blog", "/blog/sitemap.xml", "/robots.txt", "/sitemap.xml",
    "/api/media/file", "/api/auth/me", "/auth/token/example",
    "/api/landing/connect-request", "/api/onboarding/requests", "/static/js/landing.js",
])
async def test_shared_public_and_service_routes_are_not_retired(path):
    handler = AsyncMock(return_value=web.Response(text="kept"))
    request = make_mocked_request("GET", path)
    result = await server.retired_webapp_middleware(request, handler)
    assert result.status == 200
    handler.assert_awaited_once_with(request)


@pytest.mark.asyncio
async def test_canonical_misrouting_does_not_redirect_forever():
    request = make_mocked_request("GET", "/login", headers={"Host": "servgo.ru"})
    handler = AsyncMock()
    result = await server.retired_webapp_middleware(request, handler)
    assert result.status == 410
    handler.assert_not_awaited()

@pytest.mark.asyncio
async def test_canonical_book_redirect_bypasses_old_path():
    request = make_mocked_request("GET", "/book?business_id=123&service=9", headers={"Host": "servgo.ru"})
    with pytest.raises(web.HTTPFound) as result:
        await server.retired_webapp_middleware(request, AsyncMock())
    assert result.value.location == "https://servgo.ru/book/123?business_id=123&service=9"
