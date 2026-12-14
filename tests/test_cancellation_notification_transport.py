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

@pytest.mark.asyncio
async def test_telegram_gateway_failure_uses_http_status_and_retry_after(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:fake")
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = httpx.Response(503, json={"error_code": 400}, headers={"Retry-After": "120"})
    with patch.object(worker.httpx, "AsyncClient", return_value=client):
        assert await worker.send_telegram(SimpleNamespace(recipient_id=100, payload={"text": "test"})) == (
            worker.Result("retry", "http_503", 120))


def test_retry_after_date_and_invalid_header():
    from datetime import datetime
    with patch.object(worker, "utc_now", return_value=datetime(2030, 1, 7, 10)):
        assert worker.retry_after_seconds("Mon, 07 Jan 2030 10:02:00 GMT") == 121
        assert worker.retry_after_seconds("invalid") == 0
        assert worker.retry_after_seconds(None) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected,active", [
    (429, worker.Result("retry", "http_429", 90), True),
    (503, worker.Result("retry", "http_503", 90), True),
    (410, worker.Result("failed", "http_410"), False),
])
async def test_push_provider_error_classification(status, expected, active, monkeypatch):
    from unittest.mock import Mock
    sub = SimpleNamespace(id=1, user_id=7, binding_scope="account", is_active=True,
                          endpoint="https://fcm.googleapis.com/fcm/send/test",
                          p256dh="test", auth="test", failure_count=0)
    job = SimpleNamespace(recipient_id=1, payload={
        "user_id": 7, "scope": "account", "endpoint_digest": worker.endpoint_digest(sub.endpoint),
        "notification": {"title": "test"},
    })
    db = AsyncMock()
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = sub
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "fake")
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "fake")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:test@example.com")
    exc = worker.WebPushException("failure", response=SimpleNamespace(status=status, headers={"Retry-After": "90"}))
    with patch.object(worker, "webpush_async", AsyncMock(side_effect=exc)):
        result = await worker.send_push(job, db)
    assert result.state == expected.state and result.error == expected.error
    if expected.state == "retry":
        assert result.retry_after == expected.retry_after
    assert sub.is_active is active
    assert sub.failure_count == 1

@pytest.mark.asyncio
async def test_readiness_is_reported_before_slow_delivery():
    from unittest.mock import Mock
    ready = Mock()
    async def deliver(*args, **kwargs):
        ready.assert_called_once()
    with patch.object(worker, "claim", AsyncMock(side_effect=[(1, "token"), None])), \
         patch.object(worker, "deliver", AsyncMock(side_effect=deliver)):
        await worker.drain(None, on_ready=ready)
    ready.assert_called_once()


@pytest.mark.asyncio
async def test_readiness_not_reported_when_queue_claim_fails():
    from unittest.mock import Mock
    ready = Mock()
    with patch.object(worker, "claim", AsyncMock(side_effect=RuntimeError("db unavailable"))):
        with pytest.raises(RuntimeError):
            await worker.drain(None, on_ready=ready)
    ready.assert_not_called()
