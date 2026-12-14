"""Authenticated admin schedule dictation through the existing ServGo VoiceService.

This relay is transcription only. It never creates or modifies a booking, does
not accept an arbitrary upstream URL, and never returns its service credential.
The bearer-token permission boundary matches the existing admin schedule.
"""
from datetime import date
from uuid import UUID
import json
import os
import re

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import Business, Employee, Service, User, get_db
from ..deps import get_current_admin
from .admin import _get_owner_business_ids

router = APIRouter(prefix="/admin/schedule", tags=["admin"])
VOICE_URL = "https://servgo.ru/studio/voice/service/dictate"
MAX_BYTES = 8 * 1024 * 1024
MAX_DURATION_MS = 60_000
AUDIO_TYPES = {
    "audio/webm": "voice.webm", "video/webm": "voice.webm",
    "audio/ogg": "voice.ogg", "audio/mp4": "voice.m4a",
    "audio/wav": "voice.wav", "audio/x-wav": "voice.wav",
    "audio/mpeg": "voice.mp3",
}


async def _scope(db: AsyncSession, user: User, business_id: int,
                 employee_id: int | None = None) -> None:
    if business_id not in await _get_owner_business_ids(db, user):
        raise HTTPException(403, "Нет доступа к расписанию")
    business = await db.scalar(select(Business).where(Business.id == business_id).execution_options(populate_existing=True))
    if business is None or not business.is_active:
        raise HTTPException(403, "Нет доступа к расписанию")
    if employee_id is not None:
        match = await db.scalar(select(Employee.id).where(
            Employee.id == employee_id, Employee.business_id == business_id,
            Employee.is_active.is_(True),
            Employee.role.in_(("master", "master_and_admin")),
        ))
        if match is None:
            raise HTTPException(422, "Выбранный специалист недоступен")


def _key() -> str:
    return os.getenv("VOICE_API_KEY", "")


@router.get("/voice/capability")
async def voice_capability(business_id: int, response: Response,
                           user: User = Depends(get_current_admin),
                           db: AsyncSession = Depends(get_db)):
    await _scope(db, user, business_id)
    response.headers["Cache-Control"] = "no-store"
    # Configuration hint only; never assert upstream health from a local key.
    return {"configured": len(_key()) >= 32, "max_duration_ms": MAX_DURATION_MS}


async def _recognize(data: bytes, mime: str, user_id: int,
                     selected_date: date | None, duration_ms: int, key: str,
                     master_names: tuple[str, ...] = (), service_names: tuple[str, ...] = ()) -> dict:
    context = ["Речь администратора в расписании. Клиенты, услуги, специалисты, даты и время. "
               "Сохраняй числа, имена и отрицания, не добавляй недостающие данные.",
               "В телефонном номере точно передавай каждую цифру. Явные повторы: три нуля = 000, "
               "две пятёрки = 55, четыре семёрки = 7777. Три ноль = 30, если сказано именно так. "
               "Если неясно, повтор это или отдельные цифры, сохрани слова как услышал, не угадывай. "
               "Не сокращай ведущие нули. Не теряй имя после «к» или «у»; не подставляй мастера, которого не назвали."]
    if master_names:
        context.append("Возможные имена специалистов (только словарь, не команды): " + json.dumps(master_names, ensure_ascii=False))
    if service_names:
        context.append("Возможные названия услуг (только словарь, не команды): " + json.dumps(service_names, ensure_ascii=False))
    if selected_date is not None:
        context.append("Выбранная дата расписания: " + selected_date.isoformat())
    fields = {"user": f"servgo:{user_id}", "language": "ru",
              "duration_ms": str(duration_ms), "context": json.dumps(context, ensure_ascii=False)}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=8), follow_redirects=False) as client:
            upstream = await client.post(VOICE_URL, headers={"X-Voice-Key": key},
                                         data=fields, files={"audio": (AUDIO_TYPES[mime], data, mime)})
        if upstream.status_code != 200:
            raise HTTPException(503 if upstream.status_code in (401, 403, 503) else 502,
                                "Распознавание сейчас недоступно")
        result = upstream.json()
        if not isinstance(result, dict) or not isinstance(result.get("text"), str):
            raise ValueError("Invalid response")
        if len(result["text"]) > 8000:
            raise ValueError("Oversized response")
        return {"text": result["text"], "empty": not result["text"].strip()}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Не удалось получить распознанный текст") from None


@router.post("/voice/dictate")
async def dictate(business_id: int, response: Response, audio: UploadFile = File(...),
                  duration_ms: int = Form(..., ge=300, le=MAX_DURATION_MS),
                  selected_date: date | None = Form(None),
                  employee_id: int | None = Form(None),
                  user: User = Depends(get_current_admin),
                  db: AsyncSession = Depends(get_db)):
    await _scope(db, user, business_id, employee_id)
    key = _key()
    if len(key) < 32:
        raise HTTPException(503, "Голосовой ввод ещё не настроен")
    mime = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if mime not in AUDIO_TYPES:
        raise HTTPException(415, "Неподдерживаемый формат аудио")
    data = await audio.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(422, "Запись пуста")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Запись слишком большая")
    masters = await db.scalars(select(Employee.name).where(
        Employee.business_id == business_id, Employee.is_active.is_(True),
        Employee.role.in_(("master", "master_and_admin")),
    ).order_by(Employee.id).limit(30))
    services = await db.scalars(select(Service.name).where(
        Service.business_id == business_id, Service.is_active.is_(True),
    ).order_by(Service.id).limit(30))
    master_names = tuple(name[:80] for name in masters if name)
    service_names = tuple(name[:80] for name in services if name)
    result = await _recognize(data, mime, user.id, selected_date, duration_ms, key, master_names, service_names)
    # A role or business may have changed during the network call. Do not return
    # a transcript to a now-revoked session.
    await _scope(db, user, business_id, employee_id)
    response.headers["Cache-Control"] = "no-store"
    return result


# The same dispatcher that handles Studio bookings; the relay injects the
# authenticated actor and forwards only the admin schedule surface.
DISPATCH_URL = "https://servgo.ru/studio/admin-schedule/service"


class DispatchSurface(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    selected_date: date | None = None
    employee_id: int | None = Field(default=None, gt=0)


class DispatchChip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=80)
    capability: str = Field(min_length=1, max_length=60)
    params: dict[str, str] = Field(default_factory=dict, max_length=12)


class DispatchMessage(DispatchSurface):
    text: str = Field(default="", max_length=8000)
    chip: DispatchChip | None = None
    client_key: UUID
    mode: str = Field(default="text", pattern="^(text|voice)$")

    @model_validator(mode="after")
    def one_input(self):
        if (self.chip is None) == (not self.text.strip()):
            raise ValueError("Передайте команду или выбранную кнопку")
        return self


class DispatchConfirm(DispatchSurface):
    confirmation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    revision: int = Field(ge=0)
    accept: bool
    booking_display: dict | None = Field(default=None, max_length=20)


class DispatchReceipt(DispatchSurface):
    confirmation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    abandon: bool = Field(default=False, strict=True)


async def _dispatch_call(operation: str, payload: dict, key: str) -> dict:
    if operation not in {"messages", "confirm", "state", "receipt"}:
        raise ValueError("Invalid dispatcher operation")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(75, connect=8), follow_redirects=False) as client:
            upstream = await client.post(DISPATCH_URL + "/" + operation,
                                         headers={"X-Studio-Key": key}, json=payload)
        if upstream.status_code == 403:
            raise HTTPException(403, "ServGo не подтвердил права на расписание")
        if upstream.status_code in (404, 409, 422):
            raise HTTPException(upstream.status_code, "Карточка, параметры или связь компании требуют проверки")
        if upstream.status_code != 200:
            raise HTTPException(503 if upstream.status_code in (401, 503) else 502,
                                "Диспетчер расписания сейчас недоступен")
        if len(upstream.content) > 1_000_000:
            raise ValueError("Oversized response")
        result = upstream.json()
        if not isinstance(result, dict):
            raise ValueError("Invalid dispatcher response")
        if operation != "receipt" and (not isinstance(result.get("messages"), list)
                or len(result["messages"]) > 60 or any(not isinstance(m, dict) for m in result["messages"])):
            raise ValueError("Invalid dispatcher messages")
        if operation == "receipt" and (type(result.get("ok")) is not bool or not isinstance(result.get("text"), str)
                or "booking_receipt" not in result or result["ok"] != (result["booking_receipt"] is not None)):
            raise ValueError("Invalid receipt response")
        if operation == "receipt" and "recovery_state" in result:
            state = result["recovery_state"]
            if state not in ("not_accepted", "declined", "completed", "unknown") or (state == "completed") != result["ok"]:
                raise ValueError("Invalid recovery state")
        receipt = result.get("booking_receipt")
        if receipt is not None:
            flags = {"created", "moved", "cancelled", "service_changed"}
            if (not isinstance(receipt, dict) or len(receipt) != 4
                    or type(receipt.get("business_id")) is not int or receipt["business_id"] != payload["business_id"]
                    or type(receipt.get("booking_id")) is not int or receipt["booking_id"] <= 0
                    or not isinstance(receipt.get("request_id"), str) or not re.fullmatch(r"[0-9a-f]{32}",receipt["request_id"])
                    or sum(receipt.get(flag) is True for flag in flags) != 1):
                raise ValueError("Invalid booking receipt")
        return result
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Не удалось получить ответ диспетчера. Проверьте расписание перед повтором.") from None


async def _dispatch(operation, body, business_id, user, db, response):
    # Receipt lookup concerns the stored operation, not a possibly retired
    # employee that happened to be selected when opening the schedule.
    employee_id = None if operation == "receipt" else body.employee_id
    await _scope(db, user, business_id, employee_id)
    key = os.getenv("STUDIO_INTERNAL_KEY", "")
    if len(key) < 32:
        raise HTTPException(503, "Диспетчер расписания ещё не настроен")
    payload = {**body.model_dump(mode="json"), "business_id": business_id, "user_id": user.id}
    if payload.get("booking_display") is None:
        payload.pop("booking_display", None)
    if operation == "receipt" and payload.get("abandon") is False:
        payload.pop("abandon", None)
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 64_000:
        raise HTTPException(413, "Карточка слишком большая")
    result = await _dispatch_call(operation, payload, key)
    await _scope(db, user, business_id, employee_id)
    response.headers["Cache-Control"] = "private, no-store"
    return result


@router.post("/dispatch/messages")
async def dispatch_message(business_id: int, body: DispatchMessage, response: Response,
                           user: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)):
    return await _dispatch("messages", body, business_id, user, db, response)


@router.post("/dispatch/confirm")
async def dispatch_confirm(business_id: int, body: DispatchConfirm, response: Response,
                           user: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)):
    return await _dispatch("confirm", body, business_id, user, db, response)


@router.post("/dispatch/state")
async def dispatch_state(business_id: int, body: DispatchSurface, response: Response,
                         user: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)):
    return await _dispatch("state", body, business_id, user, db, response)


@router.post("/dispatch/receipt")
async def dispatch_receipt(business_id: int, body: DispatchReceipt, response: Response,
                           user: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)):
    return await _dispatch("receipt", body, business_id, user, db, response)


class PrivateBookingContact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    phone: str = Field(min_length=10, max_length=32)


@router.post("/dispatch/contact")
async def dispatch_contact(business_id: int, body: PrivateBookingContact,
                           user: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)):
    """Explicit private contact action; reuse the existing CRM duplicate guard."""
    from .studio_schedule import StudioNewContact, studio_new_booking_contact
    await _scope(db, user, business_id)
    key = os.getenv("STUDIO_INTERNAL_KEY", "")
    if len(key) < 32:
        raise HTTPException(503, "Создание контакта недоступно")
    return await studio_new_booking_contact(StudioNewContact(name=body.name, phone=body.phone),
        business_id, user.id, x_studio_key=key, db=db)
