from datetime import date
from bot.services.push_routes import staff_push_url


def test_owner_notification_routes_to_own_business_and_date():
    args = dict(business_id=3, booking_id=42, booking_date=date(2026, 12, 1), owner=True)
    assert staff_push_url(**args) == "/admin/schedule?business_id=3&date=2026-12-01&booking_id=42"
    assert staff_push_url(**args, payment=True) == "/admin/prepayments?business_id=3&booking_id=42"


def test_staff_without_ownership_never_gets_owner_payment_route():
    args = dict(business_id=3, booking_id=42, booking_date=date(2026, 12, 1), owner=False)
    assert staff_push_url(**args) == "/master?date=2026-12-01&booking_id=42"
    assert staff_push_url(**args, payment=True) == staff_push_url(**args)
