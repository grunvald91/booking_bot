"""One transactional cancellation operation for authenticated clients."""
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.booking_changes import local_now
from database.client_cancellation_policy import CancellationDenial, cancellation_denial
from database.crud import release_subscription_usage
from database.models import Booking

logger = logging.getLogger(__name__)

_ERRORS = {
    CancellationDenial.NOT_FOUND: (404, "Booking not found"),
    CancellationDenial.NOT_OWNER: (403, "Not your booking"),
    CancellationDenial.INVALID_STATUS: (400, "Cannot cancel this booking"),
    CancellationDenial.TOO_LATE: (400, "Cancellation is only available more than 2 hours before the booking"),
}


class ClientCancellationError(ValueError):
    def __init__(self, reason: CancellationDenial):
        self.reason = reason
        self.status_code, self.detail = _ERRORS[reason]
        super().__init__(self.detail)


async def cancel_client_booking(
    db: AsyncSession, booking_id: int, client_id: int, *, send_client_telegram: bool = True
) -> Booking:
    """Owns the commit. Re-evaluates the rule after acquiring the row lock.

    Ordinary cancellation changes exactly one booking, not a payment/visit group.
    The committed winner alone dispatches the cancellation event.
    """
    try:
        booking = (await db.execute(
            select(Booking)
            .where(Booking.id == booking_id)
            .with_for_update()
            .execution_options(populate_existing=True)
            .options(
                selectinload(Booking.business),
                selectinload(Booking.service),
                selectinload(Booking.employee),
                selectinload(Booking.client),
            )
        )).scalar_one_or_none()
        if booking is None:
            raise ClientCancellationError(CancellationDenial.NOT_FOUND)
        reason = cancellation_denial(booking, client_id, local_now())
        if reason is not None:
            raise ClientCancellationError(reason)

        booking.status = "cancelled"
        booking.version = (booking.version or 1) + 1
        usage_id = booking.subscription_usage_id
        if usage_id is not None:
            # Remove the reverse FK before deleting the usage in the same transaction.
            booking.subscription_usage_id = None
            await release_subscription_usage(db, usage_id, commit=False)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    try:
        from bot.services.notification_events import dispatch_booking_event
        # A delivery rollback must not expire the committed booking returned
        # to the HTTP/Telegram adapter. Use a separate post-commit session.
        async with AsyncSession(bind=db.bind, expire_on_commit=False) as delivery_db:
            await dispatch_booking_event(
                [booking], delivery_db, "booking_cancelled",
                include_client=True, staff_audience="all",
                send_client_telegram=send_client_telegram,
            )
    except Exception:
        logger.exception("Booking-cancelled notification failed for booking %s", booking_id)
    return booking
