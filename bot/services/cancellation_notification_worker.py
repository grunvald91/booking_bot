"""Bounded retry worker for durable client cancellation deliveries.

Reservation is separate from the durable start of a send attempt. A crash
before starting the attempt does not consume the retry budget. Expired leases
are recovered; row locks fence stale workers while sending.
Remote acceptance followed by a lost response/commit can still duplicate
a notification: Telegram sendMessage has no idempotency key.
"""
import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from uuid import uuid4

import httpx
from pywebpush import WebPushException, webpush_async
from sqlalchemy import select

from bot.services.cancellation_notification_plan import endpoint_digest
from bot.services.push_binding import trusted_push_endpoint
from bot.services.webpush import _status_from_exception, webpush_configured
from database.client_cancellation_outbox import CancellationDelivery
from database.models import PushSubscription
from datetime_utils import utc_now

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 6
LEASE_SECONDS = 60
BACKOFF_SECONDS = (15, 60, 300, 900, 3600)
SEND_TIMEOUT = 20
_worker_ready = False


@dataclass(frozen=True)
class Result:
    state: str  # delivered / retry / failed
    error: str | None = None
    retry_after: int = 0


def retry_after_seconds(value):
    """Retry-After can be delay-seconds or an HTTP date."""
    try:
        seconds = int(value)
    except (ValueError, TypeError, OverflowError):
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = int((when - utc_now().replace(tzinfo=timezone.utc)).total_seconds()) + 1
        except (ValueError, TypeError, OverflowError, AttributeError):
            return 0
    return max(0, seconds)


def status_result(status, *, retry_after=0):
    if status is None or status in (408, 425, 429) or 500 <= status < 600:
        return Result("retry", f"http_{status}" if status else "transport_unknown", retry_after)
    return Result("failed", f"http_{status}")


async def send_telegram(job):
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        return Result("retry", "telegram_not_configured")
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json={
                "chat_id": job.recipient_id, "text": job.payload["text"],
                "parse_mode": "HTML", "disable_web_page_preview": True,
            })
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if response.status_code == 200 and body.get("ok") is True:
            return Result("delivered")
        status = response.status_code
        if status == 200:
            status = body.get("error_code")
            if not isinstance(status, int) or status == 200:
                return Result("retry", "telegram_response_unknown")
        parameters = body.get("parameters") or {}
        retry_after = parameters.get("retry_after", 0) if isinstance(parameters, dict) else 0
        return status_result(status, retry_after=max(
            retry_after_seconds(retry_after),
            retry_after_seconds(response.headers.get("Retry-After")),
        ))
    except httpx.TimeoutException:
        return Result("retry", "telegram_timeout_unknown")
    except httpx.RequestError:
        return Result("retry", "telegram_transport_unknown")


async def send_push(job, db):
    # A subscription can be removed or rebound after the event was queued.
    # Lock it through the bounded send so re-enrollment cannot race the check.
    sub = (await db.execute(select(PushSubscription).where(
        PushSubscription.id == job.recipient_id
    ).with_for_update())).scalar_one_or_none()
    p = job.payload
    if (sub is None or not sub.is_active or sub.user_id != p["user_id"]
            or sub.binding_scope != p["scope"] or endpoint_digest(sub.endpoint) != p["endpoint_digest"]):
        return Result("failed", "push_subscription_changed")
    if not trusted_push_endpoint(sub.endpoint):
        sub.is_active = False
        return Result("failed", "push_endpoint_untrusted")
    if not webpush_configured():
        return Result("retry", "push_not_configured")
    try:
        await webpush_async(
            subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=json.dumps(p["notification"], ensure_ascii=False),
            vapid_private_key=os.environ["VAPID_PRIVATE_KEY"].strip(),
            vapid_claims={"sub": os.environ["VAPID_SUBJECT"].strip()},
            ttl=86400, timeout=10,
        )
        sub.last_success_at = utc_now()
        sub.failure_count = 0
        sub.updated_at = utc_now()
        return Result("delivered")
    except WebPushException as exc:
        status = _status_from_exception(exc)
        if status in (404, 410):
            sub.is_active = False
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        result = status_result(status, retry_after=retry_after_seconds(headers.get("Retry-After")))
    except Exception:
        result = Result("retry", "push_transport_unknown")
    sub.failure_count = (sub.failure_count or 0) + 1
    sub.updated_at = utc_now()
    return result


async def send(job, db):
    if job.channel == "telegram":
        return await send_telegram(job)
    if job.channel == "webpush":
        return await send_push(job, db)
    return Result("failed", "unknown_channel")


def finish(job, state, error, now):
    job.state = state
    job.last_error = error
    job.completed_at = now
    job.lease_token = None
    # The message may contain personal data. Retain recipient, outcome and
    # attempt count, not the message body, after a terminal outcome.
    job.payload = {}


def log_terminal_failure(job):
    if job.state == "failed":
        logger.warning("Cancellation notification undelivered event=%s delivery=%s channel=%s attempts=%s reason=%s",
                       job.event_id, job.id, job.channel, job.attempts, job.last_error)


async def claim(sessions):
    async with sessions() as db:
        now = utc_now()
        job = (await db.execute(select(CancellationDelivery).where(
            CancellationDelivery.state.in_(("pending", "leased", "sending")),
            CancellationDelivery.next_attempt_at <= now,
        ).order_by(CancellationDelivery.next_attempt_at, CancellationDelivery.id)
            .limit(1).with_for_update(skip_locked=True))).scalar_one_or_none()
        if job is None:
            return None
        if job.attempts >= MAX_ATTEMPTS:
            finish(job, "failed", "attempts_exhausted_after_lease", now)
            await db.commit()
            log_terminal_failure(job)
            return (job.id, None)
        token = str(uuid4())
        job.state = "leased"
        job.lease_token = token
        job.next_attempt_at = now + timedelta(seconds=LEASE_SECONDS)
        job_id = job.id
        await db.commit()
        return job_id, token


async def locked_job(db, job_id):
    return (await db.execute(select(CancellationDelivery).where(
        CancellationDelivery.id == job_id
    ).with_for_update())).scalar_one_or_none()


def owns_lease(job, token, state):
    return (job is not None and job.state == state and job.lease_token == token
            and job.next_attempt_at > utc_now())


async def begin_attempt(sessions, job_id, token):
    async with sessions() as db:
        job = await locked_job(db, job_id)
        if not owns_lease(job, token, "leased"):
            return False
        # Persist only actually started attempts. A lost reservation has not
        # called the provider and can be reclaimed without consuming an attempt.
        job.attempts += 1
        job.state = "sending"
        job.next_attempt_at = utc_now() + timedelta(seconds=LEASE_SECONDS)
        await db.commit()
        return True


async def deliver(sessions, job_id, token, *, transport=send):
    if not await begin_attempt(sessions, job_id, token):
        return
    async with sessions() as db:
        job = await locked_job(db, job_id)
        if not owns_lease(job, token, "sending"):
            return
        try:
            result = await asyncio.wait_for(transport(job, db), timeout=SEND_TIMEOUT)
        except asyncio.TimeoutError:
            result = Result("retry", "send_timeout_unknown")
        except Exception:
            # Do not leak endpoint keys, tokens or private payloads to logs.
            result = Result("retry", "transport_exception")
        now = utc_now()
        if result.state == "delivered":
            finish(job, "delivered", None, now)
        elif result.state == "failed" or job.attempts >= MAX_ATTEMPTS:
            finish(job, "failed", result.error or "attempts_exhausted", now)
        else:
            job.state = "pending"
            job.last_error = result.error
            job.lease_token = None
            delay = max(BACKOFF_SECONDS[job.attempts - 1], result.retry_after)
            job.next_attempt_at = now + timedelta(seconds=delay)
        await db.commit()
        log_terminal_failure(job)


async def drain(sessions, *, limit=20, transport=send, on_ready=None, should_stop=None):
    for index in range(limit):
        if should_stop is not None and should_stop():
            break
        claimed = await claim(sessions)
        if index == 0 and on_ready is not None:
            on_ready()
        if claimed is None:
            break
        job_id, token = claimed
        # A reservation that raced shutdown safely expires without consuming
        # an attempt. Never start another provider call after the stop gate.
        if should_stop is not None and should_stop():
            break
        if token is not None:
            await deliver(sessions, job_id, token, transport=transport)


def mark_worker_ready():
    global _worker_ready
    if not _worker_ready:
        logger.info("Cancellation outbox worker ready")
        _worker_ready = True


async def run_cancellation_notifications(*, should_stop=None):
    from database.database import async_session_maker
    global _worker_ready
    try:
        # A successful queue claim proves readiness without waiting for a long
        # backlog of network calls. Subsequent failures invalidate readiness.
        await drain(async_session_maker, on_ready=mark_worker_ready, should_stop=should_stop)
    except Exception as exc:
        # SQLAlchemy errors can contain serialized private notification bodies.
        logger.error("Cancellation outbox worker failed: %s", type(exc).__name__)
        _worker_ready = False
