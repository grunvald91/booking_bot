"""Snapshot the existing cancellation notification targets in the booking transaction.

No transport calls here. Staff/client messages and routing match the existing
booking_cancelled event. Keep separate logical audiences even if a customer
also happens to be a staff member, as in the original dispatcher.
"""
import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.notification_events import _staff_telegram_targets, _staff_message, _client_message
from bot.services.webpush import _staff_user_ids
from bot.services.push_binding import ACCOUNT_SCOPE, client_scopes
from bot.services.push_routes import staff_push_url
from database.models import Booking, PushSubscription
from database.client_cancellation_outbox import CancellationEvent, CancellationDelivery


def endpoint_digest(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()


async def enqueue_cancellation(db: AsyncSession, booking: Booking, *, send_client_telegram: bool) -> int:
    event = CancellationEvent(booking_id=booking.id, booking_version=booking.version,
                              business_id=booking.business_id)
    db.add(event)
    await db.flush()
    bookings = [booking]
    kind = "booking_cancelled"

    def add(audience, channel, recipient_id, payload):
        db.add(CancellationDelivery(event_id=event.id, audience=audience, channel=channel,
                                    recipient_id=recipient_id, payload=payload))

    staff_text = _staff_message(bookings, kind)
    for chat_id in await _staff_telegram_targets(bookings, db, "all"):
        add("staff", "telegram", chat_id, {"text": staff_text})
    if send_client_telegram and booking.client and (booking.client.telegram_id or 0) > 0:
        add("client", "telegram", booking.client.telegram_id, {"text": _client_message(bookings, kind)})

    staff_ids = await _staff_user_ids(bookings, db, "all")
    owner_ids = await _staff_user_ids(bookings, db, "owner")
    when = f"{booking.booking_date.strftime('%d.%m.%Y')} в {booking.booking_time.strftime('%H:%M')}"
    client_name = booking.client.full_name if booking.client else "Клиент"
    service = booking.service.name if booking.service else "Запись"
    business = booking.business.name if booking.business else "ServGo"

    def push(audience, sub, notification):
        # Do not persist the endpoint/keys. Recheck identity and scope at delivery;
        # an endpoint rebound to another account must not receive old messages.
        add(audience, "webpush", sub.id, {
            "user_id": sub.user_id, "scope": sub.binding_scope,
            "endpoint_digest": endpoint_digest(sub.endpoint),
            "notification": notification,
        })

    if staff_ids:
        rows = await db.scalars(select(PushSubscription).where(
            PushSubscription.user_id.in_(staff_ids),
            PushSubscription.binding_scope == ACCOUNT_SCOPE,
            PushSubscription.is_active.is_(True),
        ))
        for sub in rows:
            push("staff", sub, {
                "title": "❌ Запись отменена",
                "body": f"{client_name} · {when} · {service}",
                "booking_id": booking.id,
                "tag": f"servgo-staff-event-{kind}-{booking.id}",
                "event_kind": kind,
                "url": staff_push_url(business_id=booking.business_id, booking_id=booking.id,
                                      booking_date=booking.booking_date, owner=sub.user_id in owner_ids,
                                      payment=False),
            })
    rows = await db.scalars(select(PushSubscription).where(
        PushSubscription.user_id == booking.client_id,
        PushSubscription.binding_scope.in_(client_scopes(bookings)),
        PushSubscription.is_active.is_(True),
    ))
    for sub in rows:
        push("client", sub, {
            "title": "❌ Запись отменена",
            "body": f"{business} · {when}",
            "url": f"/b/{booking.notify_token}" if booking.notify_token else "/my",
            "booking_id": booking.id,
            "tag": f"servgo-client-event-{kind}-{booking.id}",
        })
    await db.flush()
    return event.id
