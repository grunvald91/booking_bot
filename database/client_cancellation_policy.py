"""Pure client cancellation rule. Dates and now are in the schedule's local time."""
from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import Protocol


class BookingData(Protocol):
    client_id: int
    status: str
    booking_date: date
    booking_time: time


class CancellationDenial(str, Enum):
    NOT_FOUND = "not_found"
    NOT_OWNER = "not_owner"
    INVALID_STATUS = "invalid_status"
    TOO_LATE = "too_late"


def cancellation_denial(
    booking: BookingData, client_id: int, now: datetime
) -> CancellationDenial | None:
    """None means allowed; both timestamps are naive schedule-local values."""
    if booking.client_id != client_id:
        return CancellationDenial.NOT_OWNER
    if booking.status not in ("pending", "confirmed"):
        return CancellationDenial.INVALID_STATUS
    starts = datetime.combine(booking.booking_date, booking.booking_time)
    if starts <= now + timedelta(hours=2):
        return CancellationDenial.TOO_LATE
    return None
