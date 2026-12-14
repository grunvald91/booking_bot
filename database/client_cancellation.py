"""One transactional cancellation operation for authenticated clients."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.booking_changes import local_now
from database.client_cancellation_policy import CancellationDenial, cancellation_denial
from database.crud import release_subscription_usage
from database.models import Booking

from bot.services.cancellation_notification_plan import enqueue_cancellation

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
    The committed winner alone enqueues the cancellation event.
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
        await enqueue_cancellation(db, booking, send_client_telegram=send_client_telegram)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return booking
