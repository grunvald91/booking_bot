"""
Web Push subscription endpoints for ServGo PWA.

A subscription may be attached either to the authenticated user or, immediately
after a guest booking, to the booking owner resolved by the booking notify_token.
"""

from datetime_utils import utc_now
from secrets import compare_digest, token_urlsafe
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from bot.services.push_binding import ACCOUNT_SCOPE, LEGACY_SCOPE, booking_scope, trusted_push_endpoint
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..database import Booking, PushSubscription, User, get_db
from ..deps import get_current_user_optional

router = APIRouter()


class PushKeysIn(BaseModel):
    p256dh: str = Field(min_length=1, max_length=1024)
    auth: str = Field(min_length=1, max_length=1024)


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=8, max_length=4096)
    keys: PushKeysIn
    notify_token: Optional[str] = Field(default=None, max_length=128)
    enrollment_id: Optional[str] = Field(default=None, min_length=22, max_length=22, pattern=r'^[A-Za-z0-9_-]+


async def _resolve_subscription_user(
    body: PushSubscriptionIn,
    user: Optional[User],
    db: AsyncSession,
) -> tuple[User, str]:
    if not body.notify_token:
        if user:
            return user, ACCOUNT_SCOPE
        raise HTTPException(status_code=401, detail="Authentication or booking notify token required")

    booking_result = await db.execute(
        select(Booking).where(Booking.notify_token == body.notify_token)
    )
    booking = booking_result.scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    if user:
        if booking.client_id != user.id:
            raise HTTPException(status_code=403, detail="Booking belongs to another account")
        return user, ACCOUNT_SCOPE

    user_result = await db.execute(select(User).where(User.id == booking.client_id))
    booking_user = user_result.scalar_one_or_none()
    if not booking_user:
        raise HTTPException(status_code=404, detail="Booking client not found")
    return booking_user, booking_scope(booking.id)


def _same_keys(subscription: PushSubscription, body: PushSubscriptionIn) -> bool:
    # Browser-held subscription secrets are required even to revoke an endpoint.
    return (compare_digest(subscription.p256dh.encode(), body.keys.p256dh.encode())
            and compare_digest(subscription.auth.encode(), body.keys.auth.encode()))


# Reserve a separate inactive state in binding_scope. A real scope is only
# published when the corresponding one-time enrollment is activated.
# 22-character nonce + prefix + even a 64-bit booking ID fits VARCHAR(64).
_PENDING_PREFIX = "pending:"
_RETIRED_SCOPE = "retired"


def _pending_scope(enrollment_id: str, scope: str) -> str:
    return f"{_PENDING_PREFIX}{enrollment_id}:{scope}"


def _retire(subscription: PushSubscription) -> None:
    subscription.is_active = False
    subscription.binding_scope = _RETIRED_SCOPE
    subscription.updated_at = utc_now()


@router.post("/prepare-subscription")
async def prepare_subscription(
    body: PushSubscriptionIn,
    response: Response,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    """Authorize a fresh browser enrollment, without enabling delivery.

    A delayed prepare can at worst replace an inactive pending enrollment.
    Only the matching one-time activation may make it active.
    """
    response.headers["Cache-Control"] = "private, no-store"
    owner, scope = await _resolve_subscription_user(body, user, db)
    if not trusted_push_endpoint(body.endpoint):
        raise HTTPException(422, 'Unsupported browser push provider')
    subscription = await db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint).with_for_update())
    enrollment_id = token_urlsafe(16)
    pending = _pending_scope(enrollment_id, scope)
    if subscription:
        if subscription.is_active or not _same_keys(subscription, body):
            raise HTTPException(409, "Reset the previous browser subscription first")
        subscription.user_id = owner.id
        subscription.binding_scope = pending
        subscription.updated_at = utc_now()
    else:
        db.add(PushSubscription(
            user_id=owner.id, endpoint=body.endpoint, binding_scope=pending,
            p256dh=body.keys.p256dh, auth=body.keys.auth, is_active=False,
        ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Subscription changed concurrently; retry") from None
    return {"enrollment_id": enrollment_id}


@router.post("/subscription-status")
async def subscription_status(
    body: PushSubscriptionIn,
    response: Response,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    owner, scope = await _resolve_subscription_user(body, user, db)
    sub = await db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == owner.id,
        PushSubscription.is_active.is_(True), PushSubscription.binding_scope == scope,
    ))
    return {"enabled": bool(sub and _same_keys(sub, body))}


@router.post("/revoke")
async def revoke_browser_subscription(
    body: PushSubscriptionIn,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Only revoke; never disclose the owner or whether an endpoint exists.

    Proof of both browser-held keys allows logout from an expired session or
    an anonymous guest booking, without keeping any booking credential.
    """
    response.headers["Cache-Control"] = "private, no-store"
    sub = await db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint).with_for_update())
    if sub and _same_keys(sub, body):
        # Also invalidate a prepared-but-not-yet-activated enrollment.
        _retire(sub)
        await db.commit()
    return {"ok": True}


@router.get("/vapid-public-key")
async def vapid_public_key():
    import os

    public_key = os.getenv("VAPID_PUBLIC_KEY", "").strip()
    if not public_key:
        raise HTTPException(status_code=503, detail="Web Push is not configured")
    return {"public_key": public_key}


@router.post("/subscribe")
async def subscribe(
    body: PushSubscriptionIn,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    owner, scope = await _resolve_subscription_user(body, user, db)

    if not trusted_push_endpoint(body.endpoint):
        raise HTTPException(422, 'Unsupported browser push provider')
    result = await db.execute(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint).with_for_update()
    )
    subscription = result.scalar_one_or_none()

    if not subscription or not _same_keys(subscription, body) or subscription.user_id != owner.id:
        raise HTTPException(409, "Prepare a fresh browser subscription first")
    if subscription.is_active:
        # Legacy clients may acknowledge an already active binding, but can
        # never re-enable a revoked binding without a fresh enrollment.
        if subscription.binding_scope != scope:
            raise HTTPException(409, "Reset the previous browser subscription first")
        return {"ok": True}
    if not body.enrollment_id or not compare_digest(
        subscription.binding_scope, _pending_scope(body.enrollment_id, scope)
    ):
        raise HTTPException(409, "Browser subscription enrollment expired")
    subscription.binding_scope = scope
    subscription.is_active = True
    subscription.failure_count = 0
    subscription.updated_at = utc_now()

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Subscription changed concurrently; retry') from None

    # Guest PWA subscriptions are created only after the booking response gives
    # the browser a notify_token. Deliver the already-created booking event now
    # so guest clients get the same immediate PWA confirmation as authenticated
    # clients. Prepayment-gated bookings wait for owner confirmation.
    if body.notify_token and scope != ACCOUNT_SCOPE:
        try:
            booking_result = await db.execute(
                select(Booking)
                .where(Booking.notify_token == body.notify_token)
                .options(
                    selectinload(Booking.business),
                    selectinload(Booking.service),
                    selectinload(Booking.employee),
                    selectinload(Booking.client),
                )
            )
            booking = booking_result.scalar_one_or_none()
            if booking and booking.client_id == owner.id and booking.status in ("pending", "confirmed", "prepayment_confirmed"):
                from bot.services.webpush import send_webpush_to_subscriptions
                event_kind = (
                    "rental_request_created"
                    if getattr(booking, "duration_minutes", None) is not None
                    else "booking_created"
                )
                # Bootstrap only the just-enrolled device, not every subscription
                # belonging to the account or another booking.
                await send_webpush_to_subscriptions([subscription], {
                    'title': 'ServGo', 'body': 'Запись создана. Откройте её для подробностей.',
                    'url': f'/b/{booking.notify_token}',
                    'tag': f'servgo-client-event-{event_kind}-{booking.id}',
                }, db)
                await db.commit()
        except Exception:
            # Subscription itself succeeded; notification bootstrap must never
            # make the endpoint fail.
            await db.rollback()

    return {"ok": True}


@router.delete("/subscribe")
async def unsubscribe(
    body: PushSubscriptionIn,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    owner, scope = await _resolve_subscription_user(body, user, db)
    result = await db.execute(
        select(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint,
            PushSubscription.user_id == owner.id,
        ).with_for_update()
    )
    subscription = result.scalar_one_or_none()
    if subscription and _same_keys(subscription, body):
        binding = subscription.binding_scope
        pending_scope = binding.split(":", 2)[-1] if binding.startswith(_PENDING_PREFIX) else None
        if binding == scope or pending_scope == scope:
            _retire(subscription)
            await db.commit()
    return {"ok": True}
)


async def _resolve_subscription_user(
    body: PushSubscriptionIn,
    user: Optional[User],
    db: AsyncSession,
) -> tuple[User, str]:
    if not body.notify_token:
        if user:
            return user, ACCOUNT_SCOPE
        raise HTTPException(status_code=401, detail="Authentication or booking notify token required")

    booking_result = await db.execute(
        select(Booking).where(Booking.notify_token == body.notify_token)
    )
    booking = booking_result.scalar_one_or_none()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    if user:
        if booking.client_id != user.id:
            raise HTTPException(status_code=403, detail="Booking belongs to another account")
        return user, ACCOUNT_SCOPE

    user_result = await db.execute(select(User).where(User.id == booking.client_id))
    booking_user = user_result.scalar_one_or_none()
    if not booking_user:
        raise HTTPException(status_code=404, detail="Booking client not found")
    return booking_user, booking_scope(booking.id)


def _same_keys(subscription: PushSubscription, body: PushSubscriptionIn) -> bool:
    # Browser-held subscription secrets are required even to revoke an endpoint.
    return (compare_digest(subscription.p256dh.encode(), body.keys.p256dh.encode())
            and compare_digest(subscription.auth.encode(), body.keys.auth.encode()))


@router.post("/subscription-status")
async def subscription_status(
    body: PushSubscriptionIn,
    response: Response,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    owner, scope = await _resolve_subscription_user(body, user, db)
    sub = await db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == owner.id,
        PushSubscription.is_active.is_(True), PushSubscription.binding_scope == scope,
    ))
    return {"enabled": bool(sub and _same_keys(sub, body))}


@router.post("/revoke")
async def revoke_browser_subscription(
    body: PushSubscriptionIn,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Only revoke; never disclose the owner or whether an endpoint exists.

    Proof of both browser-held keys allows logout from an expired session or
    an anonymous guest booking, without keeping any booking credential.
    """
    response.headers["Cache-Control"] = "private, no-store"
    sub = await db.scalar(select(PushSubscription).where(
        PushSubscription.endpoint == body.endpoint).with_for_update())
    if sub and _same_keys(sub, body) and sub.is_active:
        sub.is_active = False
        sub.updated_at = utc_now()
        await db.commit()
    return {"ok": True}


@router.get("/vapid-public-key")
async def vapid_public_key():
    import os

    public_key = os.getenv("VAPID_PUBLIC_KEY", "").strip()
    if not public_key:
        raise HTTPException(status_code=503, detail="Web Push is not configured")
    return {"public_key": public_key}


@router.post("/subscribe")
async def subscribe(
    body: PushSubscriptionIn,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    owner, scope = await _resolve_subscription_user(body, user, db)

    if not trusted_push_endpoint(body.endpoint):
        raise HTTPException(422, 'Unsupported browser push provider')
    result = await db.execute(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint).with_for_update()
    )
    subscription = result.scalar_one_or_none()

    newly_bound = not subscription or not subscription.is_active
    if subscription:
        if not _same_keys(subscription, body) or (subscription.is_active and (
            subscription.user_id != owner.id or subscription.binding_scope != scope
        )):
            raise HTTPException(status_code=409, detail="Reset the previous browser subscription first")
        subscription.user_id = owner.id
        subscription.binding_scope = scope
        subscription.p256dh = body.keys.p256dh
        subscription.auth = body.keys.auth
        subscription.is_active = True
        subscription.failure_count = 0
        subscription.updated_at = utc_now()
    else:
        subscription = PushSubscription(
            user_id=owner.id,
            binding_scope=scope,
            endpoint=body.endpoint,
            p256dh=body.keys.p256dh,
            auth=body.keys.auth,
            is_active=True,
        )
        db.add(subscription)

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, 'Subscription changed concurrently; retry') from None

    # Guest PWA subscriptions are created only after the booking response gives
    # the browser a notify_token. Deliver the already-created booking event now
    # so guest clients get the same immediate PWA confirmation as authenticated
    # clients. Prepayment-gated bookings wait for owner confirmation.
    if body.notify_token and newly_bound and scope != ACCOUNT_SCOPE:
        try:
            booking_result = await db.execute(
                select(Booking)
                .where(Booking.notify_token == body.notify_token)
                .options(
                    selectinload(Booking.business),
                    selectinload(Booking.service),
                    selectinload(Booking.employee),
                    selectinload(Booking.client),
                )
            )
            booking = booking_result.scalar_one_or_none()
            if booking and booking.client_id == owner.id and booking.status in ("pending", "confirmed", "prepayment_confirmed"):
                from bot.services.webpush import send_webpush_to_subscriptions
                event_kind = (
                    "rental_request_created"
                    if getattr(booking, "duration_minutes", None) is not None
                    else "booking_created"
                )
                # Bootstrap only the just-enrolled device, not every subscription
                # belonging to the account or another booking.
                await send_webpush_to_subscriptions([subscription], {
                    'title': 'ServGo', 'body': 'Запись создана. Откройте её для подробностей.',
                    'url': f'/b/{booking.notify_token}',
                    'tag': f'servgo-client-event-{event_kind}-{booking.id}',
                }, db)
                await db.commit()
        except Exception:
            # Subscription itself succeeded; notification bootstrap must never
            # make the endpoint fail.
            await db.rollback()

    return {"ok": True}


@router.delete("/subscribe")
async def unsubscribe(
    body: PushSubscriptionIn,
    user: Optional[User] = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
):
    owner, scope = await _resolve_subscription_user(body, user, db)
    result = await db.execute(
        select(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint,
            PushSubscription.user_id == owner.id,
            PushSubscription.binding_scope == scope,
        ).with_for_update()
    )
    subscription = result.scalar_one_or_none()
    if subscription and _same_keys(subscription, body):
        subscription.is_active = False
        subscription.updated_at = utc_now()
        await db.commit()
    return {"ok": True}
