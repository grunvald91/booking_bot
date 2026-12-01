"""Navigation-only destinations for existing authorized staff push recipients."""
from urllib.parse import urlencode


def staff_push_url(*, business_id: int, booking_id: int, booking_date, owner: bool, payment: bool = False) -> str:
    if owner:
        if payment:
            return "/admin/prepayments?" + urlencode({"business_id": business_id, "booking_id": booking_id})
        return "/admin/schedule?" + urlencode({
            "business_id": business_id, "date": booking_date.isoformat(), "booking_id": booking_id,
        })
    # The personal schedule endpoint independently verifies employee identity.
    return "/master?" + urlencode({"date": booking_date.isoformat(), "booking_id": booking_id})
