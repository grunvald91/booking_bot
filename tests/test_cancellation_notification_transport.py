"""Provider status classification, no real external messages."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from bot.services import cancellation_notification_worker as worker


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,expected", [
    (200, {"ok": True}, worker.Result("delivered")),
    (200, {"ok": False}, worker.Result("retry", "telegram_response_unknown")),
    (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 73}},
     worker.Result("retry", "http_429", 73)),
    (503, {}, worker.Result("retry", "http_503")),
    (403, {"ok": False, "error_code": 403}, worker.Result("failed", "http_403")),
])
async def test_telegram_status(status, body, expected, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:fake")
    job = SimpleNamespace(recipient_id=100, payload={"text": "test"})
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = httpx.Response(status, json=body)
    with patch.object(worker.httpx, "AsyncClient", return_value=client):
        assert await worker.send_telegram(job) == expected


@pytest.mark.asyncio
async def test_telegram_lost_response_is_not_reported_as_delivered(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:fake")
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.side_effect = httpx.ReadTimeout("response lost after acceptance")
    with patch.object(worker.httpx, "AsyncClient", return_value=client):
        assert await worker.send_telegram(SimpleNamespace(recipient_id=100, payload={"text": "test"})) == (
            worker.Result("retry", "telegram_timeout_unknown"))
