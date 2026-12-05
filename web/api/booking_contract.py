"""Booking API v1: canonical wire schemas for the existing scoped booking operations.

Transport-neutral; no database, authorization, HTTP client or booking writes.
Only trusted adapters may supply actor/business scope or execute confirmation.
Existing Studio routes retain their wire format and behavior.
"""
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

BOOKING_CONTRACT_VERSION = "1.0"
PositiveId = Annotated[int, Field(gt=0)]
ContactKey = Annotated[str, Field(pattern=r"^[um]:[1-9][0-9]{0,17}$")]
RequestId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ClockTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
DayString = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
PhoneHint = Annotated[str, Field(pattern=r"^•••• [0-9]{4}$")]

class StudioBookingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_key: str = Field(pattern=r"^[um]:[1-9][0-9]{0,17}$")
    service_id: int = Field(gt=0)
    resource_id: int = Field(gt=0)
    day: date
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


class StudioBookingCommit(StudioBookingSelection):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: int = Field(gt=0)


class StudioNewContact(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str = Field(min_length=1,max_length=160)
    phone: str = Field(min_length=10,max_length=32)


class StudioMoveSelection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    booking_id: int = Field(gt=0)
    resource_id: int = Field(gt=0)
    day: date
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


class StudioMoveCommit(StudioMoveSelection):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: int = Field(gt=0)


class StudioCancelSelection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    booking_id: int = Field(gt=0)


class StudioCancelCommit(StudioCancelSelection):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: int = Field(gt=0)


class StudioServiceSelection(BaseModel):
    model_config=ConfigDict(extra="forbid")
    booking_id: int = Field(gt=0)
    service_id: int = Field(gt=0)


class StudioServiceCommit(StudioServiceSelection):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: int = Field(gt=0)


class BookingQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookingOptionsQuery(BookingQuery):
    day: date | None = None
    service_id: PositiveId | None = None
    resource_id: PositiveId | None = None
    service_query: str = Field(default="", max_length=100)
    resource_query: str = Field(default="", max_length=100)


class BookingContactsQuery(BookingQuery):
    q: str = Field(default="", max_length=100)
    contact_key: ContactKey | None = None
    page: int = Field(default=1, ge=1, le=10000)


class BookingListQuery(BookingQuery):
    day: date | None = None
    contact_key: ContactKey | None = None
    booking_id: PositiveId | None = None


class BookingReceiptQuery(BookingQuery):
    request_id: RequestId


class BookingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BookingServiceChoice(BookingOutput):
    id: PositiveId
    name: str
    duration_minutes: int | None
    price_estimate: int | None


class BookingResourceChoice(BookingOutput):
    id: PositiveId
    name: str


class BookingSlotChoice(BookingOutput):
    resource_id: PositiveId
    times: list[ClockTime]


class BookingOptionsResult(BookingOutput):
    business_id: PositiveId
    today: DayString
    timezone: Literal["Europe/Moscow"]
    day: DayString | None
    service_id: PositiveId | None
    services: list[BookingServiceChoice] = Field(max_length=50)
    resources: list[BookingResourceChoice] = Field(max_length=50)
    slots: list[BookingSlotChoice] = Field(max_length=50)
    prepayment_enabled: bool
    business_type: str


class BookingContactChoice(BookingOutput):
    key: ContactKey
    name: str
    phone_hint: PhoneHint | None
    has_phone: bool
    stage: str


class BookingContactsResult(BookingOutput):
    business_id: PositiveId
    page: int = Field(ge=1)
    has_more: bool
    contacts: list[BookingContactChoice] = Field(max_length=10)


class BookingNewContactResult(BookingOutput):
    business_id: PositiveId
    contact_key: ContactKey
    phone_hint: PhoneHint


class BookingVisit(BookingOutput):
    booking_id: PositiveId
    client_name: str
    service_id: PositiveId
    service_name: str
    resource_id: PositiveId | None
    resource_name: str | None
    day: DayString
    time: ClockTime
    duration_minutes: int
    status: str
    version: int


class BookingListResult(BookingOutput):
    business_id: PositiveId
    bookings: list[BookingVisit] = Field(max_length=20)
    has_more: bool


class BookingPreviewBase(BookingOutput):
    business_id: PositiveId
    expires_at: int = Field(gt=0)
    timezone: Literal["Europe/Moscow"]
    fingerprint: Fingerprint


class BookingCreatePreview(BookingPreviewBase):
    business_name: str
    contact_key: ContactKey
    client_name: str
    phone_hint: PhoneHint | None
    service_id: PositiveId
    service_name: str
    resource_id: PositiveId
    resource_name: str
    day: DayString
    time: ClockTime
    duration_minutes: int
    price: int


class BookingMoveTarget(BookingOutput):
    booking_id: PositiveId
    resource_id: PositiveId
    resource_name: str
    day: DayString
    time: ClockTime


class BookingMovePreview(BookingPreviewBase):
    old: BookingVisit
    new: BookingMoveTarget


class BookingCancelPreview(BookingPreviewBase):
    old: BookingVisit
    new_status: Literal["cancelled"]


class BookingPricedVisit(BookingVisit):
    price: int
    estimated_price: int | None


class BookingServiceTarget(BookingOutput):
    booking_id: PositiveId
    service_id: PositiveId
    service_name: str
    duration_minutes: int
    price: int


class BookingServicePreview(BookingPreviewBase):
    old: BookingPricedVisit
    new: BookingServiceTarget


class BookingReceiptBase(BookingOutput):
    business_id: PositiveId
    request_id: RequestId
    booking_id: PositiveId


class BookingCreateReceipt(BookingReceiptBase):
    created: Literal[True]


class BookingMoveReceipt(BookingReceiptBase):
    moved: Literal[True]


class BookingCancelReceipt(BookingReceiptBase):
    cancelled: Literal[True]


class BookingServiceReceipt(BookingReceiptBase):
    service_changed: Literal[True]


@dataclass(frozen=True)
class BookingOperation:
    name: str
    method: Literal["GET", "POST"]
    path: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    audience: Literal["agent", "trusted_ui"]
    phase: Literal["read", "prepare", "confirm", "receipt", "private_contact"]


def _operation(name, method, suffix, input_model, output_model, audience, phase):
    return BookingOperation(name, method, "/internal/studio/" + suffix,
                            input_model, output_model, audience, phase)


# This is an administrative contract, not public/client authorization.
# Confirmation payloads and private contact data must never be exposed as model tools.
BOOKING_OPERATIONS = (
    _operation("booking_options", "GET", "booking-options", BookingOptionsQuery, BookingOptionsResult, "agent", "read"),
    _operation("find_contacts", "GET", "booking-contacts", BookingContactsQuery, BookingContactsResult, "agent", "read"),
    _operation("list_bookings", "GET", "booking-move-list", BookingListQuery, BookingListResult, "agent", "read"),
    _operation("create_contact", "POST", "booking-contacts/new", StudioNewContact, BookingNewContactResult, "trusted_ui", "private_contact"),
    _operation("prepare_booking", "POST", "booking-preview", StudioBookingSelection, BookingCreatePreview, "agent", "prepare"),
    _operation("confirm_booking", "POST", "booking-confirm", StudioBookingCommit, BookingCreateReceipt, "trusted_ui", "confirm"),
    _operation("booking_result", "GET", "booking-result", BookingReceiptQuery, BookingCreateReceipt, "trusted_ui", "receipt"),
    _operation("prepare_reschedule", "POST", "booking-move-preview", StudioMoveSelection, BookingMovePreview, "agent", "prepare"),
    _operation("confirm_reschedule", "POST", "booking-move-confirm", StudioMoveCommit, BookingMoveReceipt, "trusted_ui", "confirm"),
    _operation("reschedule_result", "GET", "booking-move-result", BookingReceiptQuery, BookingMoveReceipt, "trusted_ui", "receipt"),
    _operation("prepare_cancellation", "POST", "booking-cancel-preview", StudioCancelSelection, BookingCancelPreview, "agent", "prepare"),
    _operation("confirm_cancellation", "POST", "booking-cancel-confirm", StudioCancelCommit, BookingCancelReceipt, "trusted_ui", "confirm"),
    _operation("cancellation_result", "GET", "booking-cancel-result", BookingReceiptQuery, BookingCancelReceipt, "trusted_ui", "receipt"),
    _operation("prepare_service_change", "POST", "booking-service-preview", StudioServiceSelection, BookingServicePreview, "agent", "prepare"),
    _operation("confirm_service_change", "POST", "booking-service-confirm", StudioServiceCommit, BookingServiceReceipt, "trusted_ui", "confirm"),
    _operation("service_change_result", "GET", "booking-service-result", BookingReceiptQuery, BookingServiceReceipt, "trusted_ui", "receipt"),
)
