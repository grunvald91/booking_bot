"""Authenticated admin schedule dictation through the existing ServGo VoiceService.

This relay is transcription only. It never creates or modifies a booking, does
not accept an arbitrary upstream URL, and never returns its service credential.
The bearer-token permission boundary matches the existing admin schedule.
"""
from datetime import date
import json
import os

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import Business, Employee, User, get_db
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
                     selected_date: date | None, duration_ms: int, key: str) -> dict:
    context = ["Речь администратора в расписании. Клиенты, услуги, специалисты, даты и время. "
               "Сохраняй числа, имена и отрицания, не добавляй недостающие данные."]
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
    result = await _recognize(data, mime, user.id, selected_date, duration_ms, key)
    # A role or business may have changed during the network call. Do not return
    # a transcript to a now-revoked session.
    await _scope(db, user, business_id, employee_id)
    response.headers["Cache-Control"] = "no-store"
    return result
