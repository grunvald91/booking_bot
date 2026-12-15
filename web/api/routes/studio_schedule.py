"""Authenticated Studio scheduling and booking operations.

Calendar reads retain public slot policy. Administrative booking options and
signed create previews share the overlap policy of the manual booking form.
Writes require separate confirmation and the existing transactional insert.

Client name, phone and e-mail are included on purpose (owner decision of 22.10.2026) so the dispatcher can answer
"who is next". Notes, payment details and Telegram ids are not sent.
"""
import hmac
import hashlib
import re
import secrets
import time as clock
import json
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from ..booking_contract import (
    StudioBookingSelection,
    StudioBookingCommit,
    StudioNewContact,
    StudioMoveSelection,
    StudioMoveCommit,
    StudioCancelSelection,
    StudioCancelCommit,
    StudioServiceSelection,
    StudioServiceCommit,
    BookingOptionsResult,
    BookingContactsResult,
    BookingNewContactResult,
    BookingCreatePreview,
    BookingCreateReceipt,
    BookingListResult,
    BookingMovePreview,
    BookingMoveReceipt,
    BookingCancelPreview,
    BookingCancelReceipt,
    BookingServicePreview,
    BookingServiceReceipt,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import CRMContact, EmployeeDayOff
from ..database import Booking, Business, Employee, Service, User, get_db
from .studio_sso import _secret, studio_role

router = APIRouter()

SCHEDULE_TZ = "Europe/Moscow"  # the same zone the public slot calculation uses for "now"


class BookingRow(BaseModel):
    id: int
    date: str
    time: str
    duration_minutes: Optional[int] = None
    status: str
    service: str
    service_id: int | None = None
    resource: Optional[str] = None
    resource_id: int | None = None
    client_name: str
    client_phone: Optional[str] = None
    client_email: Optional[str] = None
    price: Optional[int] = None
    # Who booked and when the booking was made: lets the studio tell new from returning clients and see how
    # many days ahead people book. Additive: older readers ignore them.
    client_id: Optional[int] = None
    created_at: Optional[str] = None
    # False for add-ons booked together with a main service: they do not take the master's or hall's time.
    occupies_resource: bool = True


class ResourceOut(BaseModel):
    id: int
    name: str
    # Calendar dates on which this resource can work, accounting for duty and days off.
    working_dates: list[str] | None = None


class ServiceOut(BaseModel):
    id: int
    name: str
    duration_minutes: int | None = None
    price_estimate: int | None = None


class FreeSlots(BaseModel):
    date: str
    service_id: int | None = None
    resource_id: Optional[int] = None
    resource: Optional[str] = None
    times: list[str]


class ScheduleOut(BaseModel):
    today: str
    working_hours: Optional[str] = None
    break_hours: Optional[str] = None
    step_minutes: Optional[int] = None
    resources: list[ResourceOut]
    services: list[ServiceOut] = []
    bookings: list[BookingRow]
    paused_client_ids: list[int] = []
    free_slots: list[FreeSlots] = []


def _hours(start, end) -> Optional[str]:
    return f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}" if start and end else None


def _working_dates(employee: Employee, dates: list[date], off_dates: set[date]) -> list[str]:
    """Mirror resource_works duty and days-off checks without per-day database queries."""
    allowed: set[str] | None = None
    if employee.duty_schedule:
        try:
            raw = json.loads(employee.duty_schedule)
            allowed = {item for item in raw if isinstance(item, str)} if isinstance(raw, list) else set()
        except (ValueError, TypeError):
            allowed = set()  # invalid schedule is never treated as open
    return [
        day.isoformat() for day in dates
        if day not in off_dates
        and (allowed is None or day.isoformat() in allowed)
        and (allowed is not None or employee.on_duty_date is None or employee.on_duty_date == day)
    ]


@router.get("/internal/studio/schedule", response_model=ScheduleOut)
async def studio_schedule(
    business_id: int,
    date_from: date,
    date_to: date,
    user_id: Optional[int] = None,
    with_slots: bool = Query(False),
    slot_minutes: Optional[int] = Query(None, ge=1, le=24 * 60),
    slot_service_id: Optional[int] = Query(None, ge=1),
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Bookings of the business for the period (every status, so cancellations can be counted) and, when asked,
    free start times for each day and resource."""
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(status_code=403, detail="Forbidden")
    # With a user id the person's access is re-checked right now (signed in from ServGo). Without one the studio
    # answers for a company that its operator linked to this business by hand, and has already checked the sign-in.
    if user_id is not None and await studio_role(db, user_id, business_id) is None:
        raise HTTPException(status_code=403, detail="Forbidden")
    if date_to < date_from:
        raise HTTPException(status_code=422, detail="date_to is before date_from")
    # Free-start calculations are relatively expensive for multiple masters.
    if with_slots and (date_to - date_from).days >= 7:
        raise HTTPException(status_code=422, detail="Free-slot request exceeds 7 days")
    if slot_service_id is not None and (not with_slots or slot_minutes is not None):
        raise HTTPException(status_code=422, detail="Service-specific slots must use service duration")
    business = await db.get(Business, business_id)
    if business is None:
        raise HTTPException(status_code=404, detail="Business not found")

    active_services = (await db.scalars(select(Service).where(
        Service.business_id == business_id, Service.is_active.is_(True),
        Service.is_additional.is_(False),
    ).order_by(Service.id))).all()
    if slot_service_id is not None and not any(s.id == slot_service_id for s in active_services):
        raise HTTPException(status_code=404, detail="Service not found")

    resources = (await db.scalars(select(Employee).where(
        Employee.business_id == business_id, Employee.is_active.is_(True),
        Employee.role.notin_(["administrator", "admin"])
    ).order_by(Employee.id))).all()

    rows = (await db.execute(
        select(Booking, Service, Employee, User)
        .join(Service, Service.id == Booking.service_id)
        .join(User, User.id == Booking.client_id)
        .outerjoin(Employee, Employee.id == Booking.employee_id)
        .where(Booking.business_id == business_id, Booking.booking_date >= date_from,
               Booking.booking_date <= date_to)
        .order_by(Booking.booking_date, Booking.booking_time, Booking.id)
    )).all()
    # One batched days-off lookup for the entire requested interval, rather than N*M queries.
    days = [date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)]
    off_by_employee: dict[int, set[date]] = {}
    if resources:
        off_rows = (await db.execute(
            select(EmployeeDayOff.employee_id, EmployeeDayOff.date).where(
                EmployeeDayOff.employee_id.in_([resource.id for resource in resources]),
                EmployeeDayOff.date >= date_from, EmployeeDayOff.date <= date_to,
            )
        )).all()
        for employee_id, off_day in off_rows:
            off_by_employee.setdefault(employee_id, set()).add(off_day)

    # A paused CRM contact should not appear as a proposed reactivation audience.
    # No CRM notes or contact details are returned for this filter.
    paused_client_ids = list((await db.scalars(select(CRMContact.user_id).where(
        CRMContact.business_id == business_id,
        CRMContact.stage == "paused",
        CRMContact.user_id.is_not(None),
    ))).all())

    bookings = [BookingRow(
        id=booking.id, date=booking.booking_date.isoformat(), time=booking.booking_time.strftime("%H:%M"),
        duration_minutes=booking.duration_minutes or booking.resource_duration_minutes,
        status=booking.status, service=service.name, service_id=service.id,
        resource=employee.name if employee else None, resource_id=employee.id if employee else None,
        client_name=client.full_name, client_phone=client.phone, client_email=client.email,
        price=booking.estimated_price, occupies_resource=bool(booking.occupies_resource),
        client_id=booking.client_id,
        created_at=booking.created_at.isoformat() if booking.created_at else None,
    ) for booking, service, employee, client in rows]

    free_slots: list[FreeSlots] = []
    if with_slots:
        # Imported here: the client routes module is large and imports half of the API.
        from .client import get_slots
        day = date_from
        while day <= date_to:
            for resource in (resources or [None]):
                # A hall with a minimum rental time has no free start shorter than that minimum, so the window asked
                # for is at least that long; otherwise the platform's own step is used.
                minutes = slot_minutes
                if slot_service_id is None and minutes is None and resource is not None and resource.min_booking_minutes:
                    step = resource.booking_interval_minutes or business.booking_interval_minutes or 30
                    minutes = max(step, resource.min_booking_minutes)
                try:
                    slots = await get_slots(
                        business_id=business_id, date=day, service_id=slot_service_id,
                        employee_id=resource.id if resource else None, duration_minutes=minutes,
                        include_unavailable=False, exclude_booking_id=None, db=db)
                except HTTPException as exc:
                    if slot_service_id is not None and exc.status_code == 422:
                        # A resource that does not offer the selected service is not an available option.
                        continue
                    raise
                free_slots.append(FreeSlots(
                    date=day.isoformat(), service_id=slot_service_id,
                    resource_id=resource.id if resource else None,
                    resource=resource.name if resource else None, times=[slot.time for slot in slots]))
            day += timedelta(days=1)

    return ScheduleOut(
        today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date().isoformat(),
        working_hours=_hours(business.working_hours_start, business.working_hours_end),
        break_hours=_hours(business.break_start, business.break_end),
        step_minutes=business.booking_interval_minutes,
        resources=[ResourceOut(id=item.id, name=item.name,
                               working_dates=_working_dates(item, days, off_by_employee.get(item.id, set())))
                   for item in resources],
        services=[ServiceOut(id=item.id, name=item.name, duration_minutes=item.duration_minutes,
                             price_estimate=item.price) for item in active_services],
        bookings=bookings, paused_client_ids=paused_client_ids, free_slots=free_slots)


async def _admin_booking_starts(db, business, resource, service, day):
    """Manual booking availability, not customer-facing online slot policy.

    Manual insertion uses the same occupied intervals and overlap predicate.
    Every minute is a legitimate manual start, including off-grid times.
    Business hours and booking interval only order the suggestions.
    """
    from database.booking_safety import busy_resource_intervals, resource_interval_is_available

    duration = service.duration_minutes or 30  # same as insert_manual_visit
    busy = await busy_resource_intervals(db, employee_id=resource.id, dates=[day])
    midnight = datetime.combine(day, time.min)
    step = resource.booking_interval_minutes or business.booking_interval_minutes or 30
    step = step if 0 < step <= 1440 else 30
    start = business.working_hours_start or time(9)
    end = business.working_hours_end or time(18)
    preferred, in_hours, other = [], [], []
    for minute in range(1440):
        candidate = midnight + timedelta(minutes=minute)
        finish = candidate + timedelta(minutes=duration)
        if not resource_interval_is_available(candidate, duration, busy):
            continue
        label = candidate.strftime("%H:%M")
        on_grid = (minute - (start.hour * 60 + start.minute)) % step == 0
        within_hours = start <= candidate.time() < end and finish <= datetime.combine(day, end)
        if within_hours and on_grid:
            preferred.append(label)
        elif within_hours:
            in_hours.append(label)
        else:
            other.append(label)
    return preferred + in_hours + other


def _simple_admin_business(business):
    return not (business.prepayment_enabled or business.legal_documents_enabled
        or business.business_type == "venue_rental"
        or (business.working_hours_start and business.working_hours_end
            and business.working_hours_end <= business.working_hours_start))


async def _has_venue_time_price(db, resource_id):
    from database.models import VenueTimePricing
    return await db.scalar(select(VenueTimePricing.id).where(
        VenueTimePricing.employee_id == resource_id).limit(1)) is not None


@router.get("/internal/studio/booking-options", response_model=BookingOptionsResult)
async def studio_booking_options(
    business_id: int, user_id: int,
    day: date | None = None,
    service_id: int | None = Query(None, ge=1),
    resource_id: int | None = Query(None, ge=1),
    service_query: str = Query("", max_length=100),
    resource_query: str = Query("", max_length=100),
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Live role check and a contact-free booking catalogue/availability read."""
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403, "Forbidden")
    if user_id <= 0 or await studio_role(db,user_id,business_id) not in ("owner","co_owner","administrator"):
        raise HTTPException(403,"Forbidden")
    today = datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if day is not None and not today <= day <= today + timedelta(days=90):
        raise HTTPException(422,"Выберите дату в пределах 90 дней")
    business = await db.get(Business,business_id)
    if business is None or not business.is_active:
        raise HTTPException(409,"Запись в эту компанию недоступна")
    services = list((await db.scalars(select(Service).where(
        Service.business_id == business_id, Service.is_active.is_(True),
        Service.is_additional.is_(False)).order_by(Service.sort_order,Service.id))).all())
    resources = list((await db.scalars(select(Employee).where(
        Employee.business_id == business_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"])).order_by(Employee.id))).all())
    if service_id is not None and not any(s.id==service_id for s in services):
        raise HTTPException(404,"Услуга не найдена")
    if resource_id is not None and not any(r.id==resource_id for r in resources):
        raise HTTPException(404,"Мастер или ресурс не найден")
    if service_query:
        services = [s for s in services if service_query.strip().casefold() in s.name.casefold()]
    if service_id is not None:
        services = [s for s in services if s.id==service_id]
    if resource_query:
        resources = [r for r in resources if resource_query.strip().casefold() in r.name.casefold()]
    if resource_id is not None:
        resources = [r for r in resources if r.id==resource_id]
    # Never silently pick an arbitrary resource or truncate a choice.
    if len(services)>50 or len(resources)>50:
        raise HTTPException(422,"Уточните название услуги или мастера")
    selected = services[0] if len(services)==1 and service_id is not None else None
    slots = []
    if selected is not None and day is not None:
        from .client import get_slots
        # The narrow signed create flow only supports simple fixed tariffs.
        # Keep the pre-existing public consultation policy for other services
        # (rental, prepayment, complex pricing); do not suggest manual overrides
        # for a flow that cannot confirm them.
        simple = _simple_admin_business(business) and _fixed_service(selected)
        for resource in resources:
            if simple and not await _has_venue_time_price(db, resource.id):
                times = await _admin_booking_starts(db, business, resource, selected, day)
            else:
                try:
                    available = await get_slots(business_id=business_id,date=day,service_id=selected.id,
                        employee_id=resource.id,duration_minutes=None,include_unavailable=False,
                        exclude_booking_id=None,db=db)
                except HTTPException as exc:
                    if exc.status_code == 422:
                        continue
                    raise
                times = [item.time for item in available]
            slots.append({"resource_id":resource.id,"times":times})
    return JSONResponse({
        "business_id":business_id,"today":today.isoformat(),"timezone":SCHEDULE_TZ,
        "day":day.isoformat() if day else None,"service_id":service_id,
        "services":[{"id":s.id,"name":s.name,"duration_minutes":s.duration_minutes,
                     "price_estimate":s.price} for s in services],
        "resources":[{"id":r.id,"name":r.name} for r in resources],
        "slots":slots,"prepayment_enabled":bool(business.prepayment_enabled),
        "business_type":business.business_type,
    },headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/booking-contacts", response_model=BookingContactsResult)
async def studio_booking_contacts(
    business_id: int, user_id: int,
    q: str = Query("", max_length=100),
    contact_key: str | None = Query(None, pattern=r"^[um]:[1-9][0-9]{0,17}$"),
    page: int = Query(1, ge=1, le=10000),
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Reuse CRM's tenant-filtered search without exporting full contacts."""
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403,"Forbidden")
    if user_id<=0 or await studio_role(db,user_id,business_id) not in ("owner","co_owner","administrator"):
        raise HTTPException(403,"Forbidden")
    q=q.strip()
    if contact_key is not None:
        if q or page != 1:
            raise HTTPException(422,"Выберите один контакт")
        from .crm import _find, _row
        user, meta = await _find(db,business_id,contact_key)
        has_booking = user is not None and await db.scalar(select(Booking.id).where(
            Booking.business_id==business_id,Booking.client_id==user.id).limit(1)) is not None
        result={"total":1,"items":[_row(contact_key,user,meta,account_contact=has_booking)]}
    else:
        if len(q)<2:
            raise HTTPException(422,"Уточните имя или номер клиента")
        from .crm import _list_contacts
        result=await _list_contacts(db,business_id,q,"all",page,10)
    def masked(phone):
        digits="".join(c for c in (phone or "") if c.isdigit())
        return "•••• "+digits[-4:] if len(digits)>=7 else None
    return JSONResponse({"business_id":business_id,"page":page,
        "has_more":result["total"]>page*10,
        "contacts":[{"key":r["key"],"name":r["name"][:160],
                     "phone_hint":masked(r["phone"]),
                     "has_phone":bool(r["phone"]),"stage":r["stage"]}
                    for r in result["items"]]},
        headers={"Cache-Control":"private, no-store"})






async def _booking_actor(db,business_id,user_id,key):
    if not hmac.compare_digest(key.encode(),_secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403,"Forbidden")
    if user_id<=0 or await studio_role(db,user_id,business_id) not in ("owner","co_owner","administrator"):
        raise HTTPException(403,"Forbidden")


def _contact_phone(value):
    # Require an international number; accept formatted Russian 8-prefix.
    clean=re.sub(r"[ ()-]","",(value or "").strip())
    if re.fullmatch(r"8[0-9]{10}",clean):
        clean="+7"+clean[1:]
    if not re.fullmatch(r"\+[1-9][0-9]{9,14}",clean):
        raise HTTPException(422,"Укажите телефон с кодом страны")
    return clean


async def _duplicate_contact(db,business_id,phone,except_key=None):
    from .crm import _list_contacts
    # Use CRM's own tenant-scoped visibility and digit search. A possible
    # match is a reason to ask the operator, never to merge automatically.
    result=await _list_contacts(db,business_id,phone[-10:],"all",1,100)
    return result["total"]>len(result["items"]) or any(
        row["key"]!=except_key for row in result["items"])




@router.post("/internal/studio/booking-contacts/new", response_model=BookingNewContactResult)
async def studio_new_booking_contact(body: StudioNewContact,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from .crm import ContactCreateIn,insert_contact
    await _booking_actor(db,business_id,user_id,x_studio_key)
    business=await db.scalar(select(Business).where(Business.id==business_id)
        .with_for_update().execution_options(populate_existing=True))
    await _booking_actor(db,business_id,user_id,x_studio_key)
    if not business or not business.is_active:
        raise HTTPException(409,"Компания недоступна")
    phone=_contact_phone(body.phone)
    name=body.name.strip()
    if not name or not all(c.isprintable() for c in name):
        raise HTTPException(422,"Укажите имя клиента")
    if await _duplicate_contact(db,business_id,phone):
        raise HTTPException(409,"В CRM есть возможное совпадение. Выберите существующий контакт")
    meta=await insert_contact(db,business_id,ContactCreateIn(name=name,phone=phone))
    await db.commit()
    return JSONResponse({"business_id":business_id,"contact_key":f"m:{meta.id}",
                         "phone_hint":"•••• "+phone[-4:]},
                        headers={"Cache-Control":"private, no-store"})


async def _booking_preview(db,business_id,user_id,choice,key,expires_at):
    from .crm import _find, _row
    from database.booking_safety import resource_overlap_exists
    business=await db.get(Business,business_id,populate_existing=True)
    if not business or not business.is_active:
        raise HTTPException(409,"Компания недоступна")
    if not _simple_admin_business(business):
        raise HTTPException(422,"Для этого типа записи используйте штатную форму записи")
    today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if not today<=choice.day<=today+timedelta(days=90):
        raise HTTPException(422,"Выберите дату в пределах 90 дней")
    service=await db.scalar(select(Service).where(Service.business_id==business_id,
        Service.id==choice.service_id,Service.is_active.is_(True),Service.is_additional.is_(False)))
    resource=await db.scalar(select(Employee).where(Employee.business_id==business_id,
        Employee.id==choice.resource_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"])))
    if not service or not resource:
        raise HTTPException(404,"Услуга или мастер не найдены")
    if not _fixed_service(service) or await _has_venue_time_price(db, resource.id):
        raise HTTPException(422,"Сложный тариф: используйте штатную форму записи")
    user,meta=await _find(db,business_id,choice.contact_key)
    has_booking=user is not None and await db.scalar(select(Booking.id).where(Booking.business_id==business_id,
        Booking.client_id==user.id).limit(1)) is not None
    contact=_row(choice.contact_key,user,meta,account_contact=has_booking)
    if user is None:
        phone=_contact_phone(contact["phone"])
        if await _duplicate_contact(db,business_id,phone,except_key=choice.contact_key):
            raise HTTPException(409,"В CRM есть возможный дубликат. Выберите существующего клиента")
    digits="".join(c for c in (contact["phone"] or "") if c.isdigit())
    # Same overlap check as manual insertion. Preview is read-only; confirmation
    # already holds resource/day locks and rechecks before the shared insert.
    if await resource_overlap_exists(db, employee_id=resource.id, booking_date=choice.day,
            booking_time=time.fromisoformat(choice.time), duration_minutes=service.duration_minutes or 30,
            acquire_lock=False):
        raise HTTPException(409,"На выбранное время уже есть другая запись")
    preview={"business_id":business_id,**choice.model_dump(mode="json"),
        "business_name":business.name,"client_name":contact["name"][:160],
        "phone_hint":"•••• "+digits[-4:] if len(digits)>=7 else None,
        "service_name":service.name,"resource_name":resource.name,
        "duration_minutes":service.duration_minutes,"price":service.price,"timezone":SCHEDULE_TZ,
        "expires_at":expires_at}
    fingerprint=hmac.new(key.encode(),json.dumps(
        {"actor":user_id,"preview":preview,"client_id":user.id if user else None,"manual_id":meta.id if user is None else None,
         "phone":contact["phone"],"email":contact["email"],
         "account_name":user.full_name if user else None,"account_phone":user.phone if user else None,
         "account_email":user.email if user else None},
        sort_keys=True,ensure_ascii=False,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
    return {**preview,"fingerprint":fingerprint},user,service,meta


@router.post("/internal/studio/booking-preview", response_model=BookingCreatePreview)
async def studio_booking_preview(body: StudioBookingSelection,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    await _booking_actor(db,business_id,user_id,x_studio_key)
    preview,_,_,_=await _booking_preview(db,business_id,user_id,body,x_studio_key,int(clock.time())+600)
    return JSONResponse(preview,headers={"Cache-Control":"private, no-store"})


def _booking_receipt(row):
    return {"business_id":row.business_id,"request_id":row.request_id,
            "booking_id":row.booking_id,"created":True}


@router.post("/internal/studio/booking-confirm", response_model=BookingCreateReceipt)
async def studio_booking_confirm(body: StudioBookingCommit,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    from database.booking_safety import lock_resource_days
    from sqlalchemy.exc import IntegrityError
    from .admin import insert_manual_visit,notify_manual_visit
    from ..schemas import ManualBookingIn
    await _booking_actor(db,business_id,user_id,x_studio_key)
    # Refresh the ORM identity after obtaining the lock, not the pre-lock snapshot.
    await db.scalar(select(Business).where(Business.id==business_id).with_for_update()
                    .execution_options(populate_existing=True))
    await _booking_actor(db,business_id,user_id,x_studio_key)
    # Bind replay to the complete original payload, not only the preview token.
    request_digest=hashlib.sha256(json.dumps(body.model_dump(mode="json"),
        sort_keys=True,separators=(",",":")).encode()).hexdigest()
    prior=await db.get(StudioBookingRequest,body.request_id)
    if prior:
        if (prior.business_id!=business_id or prior.actor_id!=user_id or prior.operation!="create"
                or not hmac.compare_digest(prior.fingerprint,request_digest)):
            raise HTTPException(409,"Квитанция не соответствует запросу")
        return JSONResponse(_booking_receipt(prior),headers={"Cache-Control":"private, no-store"})
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка записи истекла. Проверьте новые варианты")
    choice=StudioBookingSelection.model_validate(body.model_dump(exclude={"request_id","fingerprint","expires_at"}))
    today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if not today<=choice.day<=today+timedelta(days=90):
        raise HTTPException(422,"Выберите дату в пределах 90 дней")
    if not await db.scalar(select(Employee.id).where(Employee.id==choice.resource_id,
        Employee.business_id==business_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"]))):
        raise HTTPException(404,"Мастер не найден")
    await lock_resource_days(db,choice.resource_id,[choice.day])
    if not await db.scalar(select(Service).where(Service.id==choice.service_id,
        Service.business_id==business_id).with_for_update().execution_options(populate_existing=True)):
        raise HTTPException(404,"Услуга не найдена")
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка записи истекла")
    await _booking_actor(db,business_id,user_id,x_studio_key)
    preview,user,service,meta=await _booking_preview(db,business_id,user_id,choice,x_studio_key,body.expires_at)
    if not hmac.compare_digest(preview["fingerprint"],body.fingerprint):
        raise HTTPException(409,"Условия изменились. Проверьте новую карточку")
    try:
        if user is None:
            # Lock and re-read the manual contact. Its CRM row is retained;
            # no global search/merge or guest helper with an early commit.
            meta=await db.scalar(select(CRMContact).where(
                CRMContact.id==meta.id,CRMContact.business_id==business_id,
                CRMContact.user_id.is_(None)).with_for_update().execution_options(populate_existing=True))
            if meta is None:
                raise HTTPException(409,"Контакт уже изменился. Выберите клиента заново")
            if body.expires_at<=int(clock.time()):
                raise HTTPException(410,"Карточка записи истекла")
            await _booking_actor(db,business_id,user_id,x_studio_key)
            fresh,_,_,_=await _booking_preview(db,business_id,user_id,choice,x_studio_key,body.expires_at)
            if not hmac.compare_digest(fresh["fingerprint"],body.fingerprint):
                raise HTTPException(409,"Контакт изменился. Проверьте новую карточку")
            user=User(telegram_id=-secrets.randbelow(2**60)-1,full_name=meta.name or "Клиент",
                      phone=_contact_phone(meta.phone))
            db.add(user)
            await db.flush()
            meta.user_id=user.id
        data=ManualBookingIn(business_id=business_id,service_id=choice.service_id,
            employee_id=choice.resource_id,date=choice.day,time=choice.time,
            client_name=user.full_name)
        ids=await insert_manual_visit(db,data,user,service,[choice.day],
                                     datetime.strptime(choice.time,"%H:%M").time())
        receipt=StudioBookingRequest(request_id=body.request_id,business_id=business_id,
            actor_id=user_id,fingerprint=request_digest,booking_id=ids[0])
        db.add(receipt)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409,"Запись или квитанция уже существует; проверьте состояние") from exc
    result=_booking_receipt(receipt)
    # Commit precedes notifications; a notification failure cannot undo booking.
    try:
        from sqlalchemy.orm import selectinload
        bookings=list((await db.scalars(select(Booking).where(Booking.id.in_(ids)).options(
            selectinload(Booking.client),selectinload(Booking.service),selectinload(Booking.employee)))).all())
        await notify_manual_visit(db,bookings)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Studio booking notification failed")
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/booking-result", response_model=BookingCreateReceipt)
async def studio_booking_result(business_id: int,user_id: int,
    request_id: str=Query(...,pattern=r"^[0-9a-f]{32}$"),
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    await _booking_actor(db,business_id,user_id,x_studio_key)
    row=await db.get(StudioBookingRequest,request_id)
    if not row or row.business_id!=business_id or row.actor_id!=user_id or row.operation!="create":
        raise HTTPException(404,"Квитанция не найдена")
    return JSONResponse(_booking_receipt(row),headers={"Cache-Control":"private, no-store"})






async def _move_booking(db,business_id,booking_id,lock=False):
    from sqlalchemy.orm import selectinload
    stmt=select(Booking).where(Booking.id==booking_id,Booking.business_id==business_id).options(
        selectinload(Booking.client),selectinload(Booking.service),
        selectinload(Booking.employee),selectinload(Booking.business))
    if lock:
        stmt=stmt.with_for_update().execution_options(populate_existing=True)
    booking=await db.scalar(stmt)
    if not booking:
        raise HTTPException(404,"Запись не найдена")
    return booking


def _move_summary(b):
    return {"booking_id":b.id,"client_name":b.client.full_name[:160],
            "service_id":b.service_id,"service_name":b.service.name,
            "resource_id":b.employee_id,"resource_name":b.employee.name if b.employee else None,
            "day":b.booking_date.isoformat(),"time":b.booking_time.strftime("%H:%M"),
            "duration_minutes":b.resource_duration_minutes,"status":b.status,"version":b.version}


@router.get("/internal/studio/booking-move-list", response_model=BookingListResult)
async def studio_move_list(business_id: int,user_id: int,
    day: date | None=None,contact_key: str | None=Query(None,pattern=r"^[um]:[1-9][0-9]{0,17}$"),
    booking_id: int | None=Query(None,ge=1),x_studio_key: str=Header(default=""),
    db: AsyncSession=Depends(get_db)):
    from sqlalchemy.orm import selectinload
    await _booking_actor(db,business_id,user_id,x_studio_key)
    today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if booking_id is not None:
        if day is not None or contact_key is not None:
            raise HTTPException(422,"Выберите номер записи либо фильтры")
        rows=[await _move_booking(db,business_id,booking_id)]
    else:
        stmt=select(Booking).where(Booking.business_id==business_id,
            Booking.status.in_(["pending","confirmed"]),Booking.booking_date>=(day or today),
            Booking.booking_date<=(day or today+timedelta(days=30)))
        if day is None or day==today:
            stmt=stmt.where((Booking.booking_date>today) | (Booking.booking_time>datetime.now(ZoneInfo(SCHEDULE_TZ)).time()))
        if contact_key:
            identifier=int(contact_key[2:])
            if contact_key.startswith("m:"):
                linked_id=await db.scalar(select(CRMContact.user_id).where(
                    CRMContact.id==identifier,CRMContact.business_id==business_id))
                if linked_id is None:
                    return JSONResponse({"business_id":business_id,"bookings":[],"has_more":False},
                        headers={"Cache-Control":"private, no-store"})
                identifier=linked_id
            stmt=stmt.where(Booking.client_id==identifier)
        rows=list((await db.scalars(stmt.options(selectinload(Booking.client),
            selectinload(Booking.service),selectinload(Booking.employee))
            .order_by(Booking.booking_date,Booking.booking_time,Booking.id).limit(21))).all())
    return JSONResponse({"business_id":business_id,"bookings":[_move_summary(b) for b in rows[:20]],
        "has_more":len(rows)>20},headers={"Cache-Control":"private, no-store"})


def _require_simple_future_visit(b):
    """Never change a financial or already-started visit through the narrow Studio API."""
    if (not b.business.is_active or b.business.prepayment_enabled
        or b.business.business_type=="venue_rental" or b.duration_minutes is not None
        or b.status not in ("pending","confirmed") or b.prepayment_amount is not None
        or b.prepayment_requested_at is not None or b.prepayment_confirmed_at is not None
        or b.subscription_usage_id is not None or b.price_requires_confirmation
        or not b.occupies_resource or not b.employee_id or b.resource_duration_minutes<=0):
        raise HTTPException(422,"Для этой записи используйте штатное расписание")
    now=datetime.now(ZoneInfo(SCHEDULE_TZ)).replace(tzinfo=None)
    if datetime.combine(b.booking_date,b.booking_time)<=now:
        raise HTTPException(422,"Запись уже началась. Используйте штатное расписание")


async def _move_preview(db,business_id,user_id,choice,key,expires_at,booking=None):
    from database.booking_safety import contiguous_visit_bookings,ACTIVE_BOOKING_STATUSES
    from .client import get_slots
    b=booking or await _move_booking(db,business_id,choice.booking_id)
    biz=b.business
    _require_simple_future_visit(b)
    if (not b.service.is_active or b.service.is_additional
        or b.service.pricing_type not in (None,"fixed") or b.service.is_hourly_price
        or b.service.group_pricing or b.service.tariff_description
        or (biz.working_hours_start and biz.working_hours_end and biz.working_hours_end<=biz.working_hours_start)):
        raise HTTPException(422,"Используйте штатное расписание для этой записи")
    visit=await contiguous_visit_bookings(db,b,statuses=ACTIVE_BOOKING_STATUSES)
    if len(visit)!=1:
        raise HTTPException(422,"Составной визит переносится в штатном расписании")
    today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if not today<=choice.day<=today+timedelta(days=90) or b.booking_date<today:
        raise HTTPException(422,"Выберите будущую дату")
    if (b.booking_date,b.booking_time.strftime("%H:%M"),b.employee_id)==(choice.day,choice.time,choice.resource_id):
        raise HTTPException(409,"Запись уже на этом времени")
    resource=await db.scalar(select(Employee).where(Employee.id==choice.resource_id,
        Employee.business_id==business_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"])))
    if not resource:
        raise HTTPException(404,"Мастер не найден")
    slots=await get_slots(business_id=business_id,date=choice.day,service_id=b.service_id,
        employee_id=choice.resource_id,duration_minutes=b.resource_duration_minutes,
        include_unavailable=False,exclude_booking_id=b.id,db=db)
    if choice.time not in {slot.time for slot in slots if slot.available}:
        raise HTTPException(409,"Новое время недоступно")
    result={"business_id":business_id,"old":_move_summary(b),
        "new":{**choice.model_dump(mode="json"),"resource_name":resource.name},
        "expires_at":expires_at,"timezone":SCHEDULE_TZ}
    fp=hmac.new(key.encode(),json.dumps({"actor":user_id,"operation":"move",
        "preview":result,"client_id":b.client_id,"updated":b.updated_at.isoformat() if b.updated_at else None},
        sort_keys=True,ensure_ascii=False,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
    return {**result,"fingerprint":fp}


@router.post("/internal/studio/booking-move-preview", response_model=BookingMovePreview)
async def studio_move_preview(body: StudioMoveSelection,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    await _booking_actor(db,business_id,user_id,x_studio_key)
    result=await _move_preview(db,business_id,user_id,body,x_studio_key,int(clock.time())+600)
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


def _move_receipt(row):
    return {"business_id":row.business_id,"request_id":row.request_id,
            "booking_id":row.booking_id,"moved":True}


@router.post("/internal/studio/booking-move-confirm", response_model=BookingMoveReceipt)
async def studio_move_confirm(body: StudioMoveCommit,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    from database.booking_safety import lock_resource_days
    from sqlalchemy.exc import IntegrityError
    from .admin import move_admin_visit,notify_admin_reschedule
    from ..schemas import AdminRescheduleIn
    await _booking_actor(db,business_id,user_id,x_studio_key)
    await db.scalar(select(Business).where(Business.id==business_id).with_for_update()
        .execution_options(populate_existing=True))
    await _booking_actor(db,business_id,user_id,x_studio_key)
    digest=hashlib.sha256(json.dumps(body.model_dump(mode="json"),sort_keys=True,
        separators=(",",":")).encode()).hexdigest()
    prior=await db.get(StudioBookingRequest,body.request_id)
    if prior:
        if (prior.business_id!=business_id or prior.actor_id!=user_id or prior.operation!="move"
                or not hmac.compare_digest(prior.fingerprint,digest)):
            raise HTTPException(409,"Квитанция не соответствует запросу")
        return JSONResponse(_move_receipt(prior),headers={"Cache-Control":"private, no-store"})
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    choice=StudioMoveSelection.model_validate(body.model_dump(exclude={"request_id","fingerprint","expires_at"}))
    b=await _move_booking(db,business_id,choice.booking_id,lock=True)
    # Check tenant/resource before taking advisory locks; reject forged foreign IDs.
    if not await db.scalar(select(Employee.id).where(Employee.id==choice.resource_id,
        Employee.business_id==business_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"]))):
        raise HTTPException(404,"Мастер не найден")
    _require_simple_future_visit(b)
    for rid in sorted({r for r in (b.employee_id,choice.resource_id) if r}):
        await lock_resource_days(db,rid,[b.booking_date,choice.day])
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    await _booking_actor(db,business_id,user_id,x_studio_key)
    preview=await _move_preview(db,business_id,user_id,choice,x_studio_key,body.expires_at,b)
    if not hmac.compare_digest(preview["fingerprint"],body.fingerprint):
        raise HTTPException(409,"Запись изменилась. Подготовьте новую карточку")
    try:
        visit,old_date,old_time=await move_admin_visit(db,b,AdminRescheduleIn(
            date=choice.day,time=choice.time,employee_id=choice.resource_id))
        if len(visit)!=1 or visit[0].id!=choice.booking_id:
            await db.rollback()
            raise HTTPException(409,"Состав визита изменился")
        b.version+=1
        receipt=StudioBookingRequest(request_id=body.request_id,business_id=business_id,
            actor_id=user_id,fingerprint=digest,booking_id=b.id,operation="move")
        db.add(receipt)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409,"Время уже занято или запрос повторён") from exc
    result=_move_receipt(receipt)
    await notify_admin_reschedule(db,visit,old_date,old_time,b.id)
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/booking-move-result", response_model=BookingMoveReceipt)
async def studio_move_result(business_id: int,user_id: int,
    request_id: str=Query(...,pattern=r"^[0-9a-f]{32}$"),
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    await _booking_actor(db,business_id,user_id,x_studio_key)
    row=await db.get(StudioBookingRequest,request_id)
    if not row or row.business_id!=business_id or row.actor_id!=user_id or row.operation!="move":
        raise HTTPException(404,"Квитанция не найдена")
    return JSONResponse(_move_receipt(row),headers={"Cache-Control":"private, no-store"})






async def _cancel_preview(db,business_id,user_id,choice,key,expires_at,booking=None):
    from database.booking_safety import contiguous_visit_bookings,ACTIVE_BOOKING_STATUSES
    b=booking or await _move_booking(db,business_id,choice.booking_id)
    if b.status=="cancelled":
        raise HTTPException(409,"Запись уже отменена")
    _require_simple_future_visit(b)
    visit=await contiguous_visit_bookings(db,b,statuses=ACTIVE_BOOKING_STATUSES)
    if len(visit)!=1 or visit[0].id!=b.id:
        raise HTTPException(422,"Составной визит отменяется в штатном расписании")
    result={"business_id":business_id,"old":_move_summary(b),
        "new_status":"cancelled","expires_at":expires_at,"timezone":SCHEDULE_TZ}
    fp=hmac.new(key.encode(),json.dumps({"actor":user_id,"operation":"cancel",
        "preview":result,"client_id":b.client_id,"updated":b.updated_at.isoformat() if b.updated_at else None},
        sort_keys=True,ensure_ascii=False,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
    return {**result,"fingerprint":fp}


@router.post("/internal/studio/booking-cancel-preview", response_model=BookingCancelPreview)
async def studio_cancel_preview(body: StudioCancelSelection,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    await _booking_actor(db,business_id,user_id,x_studio_key)
    result=await _cancel_preview(db,business_id,user_id,body,x_studio_key,int(clock.time())+600)
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


def _cancel_receipt(row):
    return {"business_id":row.business_id,"request_id":row.request_id,
            "booking_id":row.booking_id,"cancelled":True}


@router.post("/internal/studio/booking-cancel-confirm", response_model=BookingCancelReceipt)
async def studio_cancel_confirm(body: StudioCancelCommit,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    from database.booking_safety import lock_resource_days
    from sqlalchemy.exc import IntegrityError
    from .admin import apply_admin_visit_status,notify_admin_status
    from ..schemas import UpdateBookingStatusIn
    await _booking_actor(db,business_id,user_id,x_studio_key)
    await db.scalar(select(Business).where(Business.id==business_id).with_for_update()
        .execution_options(populate_existing=True))
    await _booking_actor(db,business_id,user_id,x_studio_key)
    digest=hashlib.sha256(json.dumps(body.model_dump(mode="json"),sort_keys=True,
        separators=(",",":")).encode()).hexdigest()
    prior=await db.get(StudioBookingRequest,body.request_id)
    if prior:
        if (prior.business_id!=business_id or prior.actor_id!=user_id or prior.operation!="cancel"
                or not hmac.compare_digest(prior.fingerprint,digest)):
            raise HTTPException(409,"Квитанция не соответствует запросу")
        return JSONResponse(_cancel_receipt(prior),headers={"Cache-Control":"private, no-store"})
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    choice=StudioCancelSelection(booking_id=body.booking_id)
    b=await _move_booking(db,business_id,choice.booking_id,lock=True)
    _require_simple_future_visit(b)
    await lock_resource_days(db,b.employee_id,[b.booking_date])
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    await _booking_actor(db,business_id,user_id,x_studio_key)
    preview=await _cancel_preview(db,business_id,user_id,choice,x_studio_key,body.expires_at,b)
    if not hmac.compare_digest(preview["fingerprint"],body.fingerprint):
        raise HTTPException(409,"Запись изменилась. Подготовьте новую карточку")
    data=UpdateBookingStatusIn(status="cancelled")
    try:
        visit,old_status=await apply_admin_visit_status(db,b,data,user_id)
        if len(visit)!=1 or visit[0].id!=choice.booking_id:
            await db.rollback()
            raise HTTPException(409,"Состав визита изменился")
        receipt=StudioBookingRequest(request_id=body.request_id,business_id=business_id,
            actor_id=user_id,fingerprint=digest,booking_id=b.id,operation="cancel")
        db.add(receipt)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409,"Запись изменилась или запрос повторён") from exc
    result=_cancel_receipt(receipt)
    await notify_admin_status(db,visit,old_status,data,choice.booking_id)
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/booking-cancel-result", response_model=BookingCancelReceipt)
async def studio_cancel_result(business_id: int,user_id: int,
    request_id: str=Query(...,pattern=r"^[0-9a-f]{32}$"),
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    await _booking_actor(db,business_id,user_id,x_studio_key)
    row=await db.get(StudioBookingRequest,request_id)
    if not row or row.business_id!=business_id or row.actor_id!=user_id or row.operation!="cancel":
        raise HTTPException(404,"Квитанция не найдена")
    return JSONResponse(_cancel_receipt(row),headers={"Cache-Control":"private, no-store"})






def _fixed_service(s):
    return (s is not None and s.is_active and not s.is_additional
        and s.pricing_type in (None,"fixed") and not s.is_hourly_price
        and not s.group_pricing and not s.tariff_description
        and s.price is not None and s.price>=0
        and s.duration_minutes is not None and 0<s.duration_minutes<=1440)


async def _service_preview(db,business_id,user_id,choice,key,expires_at,booking=None):
    from database.booking_safety import contiguous_visit_bookings,ACTIVE_BOOKING_STATUSES
    from database.models import VenueTimePricing
    from .client import get_slots
    b=booking or await _move_booking(db,business_id,choice.booking_id)
    _require_simple_future_visit(b)
    biz=b.business
    if (not _fixed_service(b.service) or biz.legal_documents_enabled
        or (biz.working_hours_start and biz.working_hours_end and biz.working_hours_end<=biz.working_hours_start)
        or await db.scalar(select(VenueTimePricing.id).where(
            VenueTimePricing.employee_id==b.employee_id).limit(1)) is not None):
        raise HTTPException(422,"Для этого тарифа используйте штатное расписание")
    if b.service_id==choice.service_id:
        raise HTTPException(409,"В записи уже эта услуга")
    visit=await contiguous_visit_bookings(db,b,statuses=ACTIVE_BOOKING_STATUSES)
    if len(visit)!=1 or visit[0].id!=b.id:
        raise HTTPException(422,"Составной визит изменяется в штатном расписании")
    service=await db.scalar(select(Service).where(Service.id==choice.service_id,
        Service.business_id==business_id).execution_options(populate_existing=True))
    if service is None:
        raise HTTPException(404,"Услуга не найдена")
    if not _fixed_service(service):
        raise HTTPException(422,"Для этого тарифа используйте штатное расписание")
    resource=await db.scalar(select(Employee).where(Employee.id==b.employee_id,
        Employee.business_id==business_id,Employee.is_active.is_(True),
        Employee.role.notin_(["administrator","admin"])))
    if not resource:
        raise HTTPException(422,"Мастер недоступен")
    slots=await get_slots(business_id=business_id,date=b.booking_date,service_id=service.id,
        employee_id=b.employee_id,duration_minutes=service.duration_minutes,
        include_unavailable=False,exclude_booking_id=b.id,db=db)
    if b.booking_time.strftime("%H:%M") not in {slot.time for slot in slots if slot.available}:
        raise HTTPException(409,"Новая услуга не помещается в текущее время")
    result={"business_id":business_id,"old":{**_move_summary(b),"price":b.service.price,
        "estimated_price":b.estimated_price},
        "new":{**choice.model_dump(mode="json"),"service_name":service.name,
            "duration_minutes":service.duration_minutes,"price":service.price},
        "expires_at":expires_at,"timezone":SCHEDULE_TZ}
    fp=hmac.new(key.encode(),json.dumps({"actor":user_id,"operation":"service",
        "preview":result,"client_id":b.client_id,"old_service_version":b.service.version,
        "new_service_version":service.version,"updated":b.updated_at.isoformat() if b.updated_at else None},
        sort_keys=True,ensure_ascii=False,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
    return {**result,"fingerprint":fp}


@router.post("/internal/studio/booking-service-preview", response_model=BookingServicePreview)
async def studio_service_preview(body: StudioServiceSelection,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    await _booking_actor(db,business_id,user_id,x_studio_key)
    result=await _service_preview(db,business_id,user_id,body,x_studio_key,int(clock.time())+600)
    return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


def _service_receipt(row):
    return {"business_id":row.business_id,"request_id":row.request_id,
            "booking_id":row.booking_id,"service_changed":True}


@router.post("/internal/studio/booking-service-confirm", response_model=BookingServiceReceipt)
async def studio_service_confirm(body: StudioServiceCommit,business_id: int,user_id: int,
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    from database.booking_safety import lock_resource_days
    from database.booking_changes import change_booking_service,BookingChangeError
    from sqlalchemy.exc import IntegrityError
    await _booking_actor(db,business_id,user_id,x_studio_key)
    await db.scalar(select(Business).where(Business.id==business_id).with_for_update()
        .execution_options(populate_existing=True))
    await _booking_actor(db,business_id,user_id,x_studio_key)
    digest=hashlib.sha256(json.dumps(body.model_dump(mode="json"),sort_keys=True,
        separators=(",",":")).encode()).hexdigest()
    prior=await db.get(StudioBookingRequest,body.request_id)
    if prior:
        if (prior.business_id!=business_id or prior.actor_id!=user_id or prior.operation!="service"
                or not hmac.compare_digest(prior.fingerprint,digest)):
            raise HTTPException(409,"Квитанция не соответствует запросу")
        return JSONResponse(_service_receipt(prior),headers={"Cache-Control":"private, no-store"})
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    choice=StudioServiceSelection(booking_id=body.booking_id,service_id=body.service_id)
    b=await _move_booking(db,business_id,choice.booking_id,lock=True)
    _require_simple_future_visit(b)
    await lock_resource_days(db,b.employee_id,[b.booking_date])
    # Freeze both catalogue rows in ID order through the commit.
    services=list((await db.scalars(select(Service).where(Service.business_id==business_id,
        Service.id.in_([b.service_id,choice.service_id])).order_by(Service.id)
        .with_for_update().execution_options(populate_existing=True))).all())
    if len(services)!=2:
        raise HTTPException(409,"Услуга не найдена или уже выбрана")
    if body.expires_at<=int(clock.time()):
        raise HTTPException(410,"Карточка истекла")
    await _booking_actor(db,business_id,user_id,x_studio_key)
    preview=await _service_preview(db,business_id,user_id,choice,x_studio_key,body.expires_at,b)
    if not hmac.compare_digest(preview["fingerprint"],body.fingerprint):
        raise HTTPException(409,"Запись или цена изменилась. Подготовьте новую карточку")
    try:
        await change_booking_service(db,b,choice.service_id)
        # Ordinary booking: keep any stored price estimate consistent with the approved catalogue price.
        b.estimated_price=preview["new"]["price"]
        receipt=StudioBookingRequest(request_id=body.request_id,business_id=business_id,
            actor_id=user_id,fingerprint=digest,booking_id=b.id,operation="service")
        db.add(receipt)
        await db.commit()
    except BookingChangeError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code,exc.detail) from None
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409,"Запись изменилась или время занято") from exc
    return JSONResponse(_service_receipt(receipt),headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/booking-service-result", response_model=BookingServiceReceipt)
async def studio_service_result(business_id: int,user_id: int,
    request_id: str=Query(...,pattern=r"^[0-9a-f]{32}$"),
    x_studio_key: str=Header(default=""),db: AsyncSession=Depends(get_db)):
    from database.models import StudioBookingRequest
    await _booking_actor(db,business_id,user_id,x_studio_key)
    row=await db.get(StudioBookingRequest,request_id)
    if not row or row.business_id!=business_id or row.actor_id!=user_id or row.operation!="service":
        raise HTTPException(404,"Квитанция не найдена")
    return JSONResponse(_service_receipt(row),headers={"Cache-Control":"private, no-store"})
