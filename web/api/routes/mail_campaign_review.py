"""Owner review and lifecycle actions for ServGo Mail campaigns."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from ..database import User, get_db

from .mail_campaign_api import campaign
from .mail_campaign_dispatch import sender_for_campaign
from .mail_campaign_store import audit, automation_status, initialize, summary, utcnow
from .owner_mail import db_open, mail_owner, owner

router = APIRouter(prefix="/owner-mail/api/campaigns", tags=["mail-reviews"])


class ReviewSelection(BaseModel):
    recipient_ids: list[str] = Field(min_length=1, max_length=1000)


class EditedMessage(BaseModel):
    subject: str = Field(min_length=3, max_length=180)
    body: str = Field(min_length=30, max_length=12000)


class CampaignLaunch(BaseModel):
    start_at: datetime | None = None
    legal_basis_confirmed: bool = False


class ReplyTag(BaseModel):
    label: Literal["interested", "neutral", "not_interested"]


@router.post("/{campaign_id}/prepare")
def prepare(campaign_id: str, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        row = campaign(db, campaign_id)
        if row["status"] not in ("draft", "paused"):
            raise HTTPException(409, "Приостановите кампанию для подготовки")
        return {"queued": _queue_preparation(db, campaign_id)}


def _queue_preparation(db, campaign_id: str) -> int:
    updated = db.execute(
        "UPDATE campaign_recipient SET status='research_queued' "
        "WHERE campaign_id=? AND status IN ('new','draft_error')", (campaign_id,))
    audit(db, campaign_id, "research_queued", info=str(updated.rowcount))
    return updated.rowcount


async def _studio_owner(user_id, key, db):
    from .studio_sso import _secret
    if not hmac.compare_digest(key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403, "Forbidden")
    user = await db.get(User, user_id) if user_id > 0 else None
    if user is None or not owner(user):
        raise HTTPException(403, "Нет доступа к Mail")


def _studio_campaign(db, campaign_id):
    if not re.fullmatch(r"[0-9a-f]{32}", campaign_id):
        raise HTTPException(422, "Неверная кампания")
    row = campaign(db, campaign_id)
    if row["company_id"] != "":
        raise HTTPException(404, "Кампания ServGo не найдена")
    return row


def _preparation_snapshot(db, campaign_id, *, include_ids=False):
    row = _studio_campaign(db, campaign_id)
    pending = db.execute(
        "SELECT id,status,email,company,website,notes FROM campaign_recipient "
        "WHERE campaign_id=? AND status IN ('new','draft_error') ORDER BY id",
        (campaign_id,)).fetchall()
    # Bind approval to the exact records and campaign brief, not just a count.
    fingerprint = hashlib.sha256(json.dumps(
        [campaign_id, row["status"], row["name"], row["objective"], row["company_brief"],
         [list(item) for item in pending]], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    result = {"campaign_id": campaign_id, "name": row["name"], "status": row["status"],
              "eligible": len(pending), "fingerprint": fingerprint}
    if include_ids:
        result["recipient_ids"] = [item["id"] for item in pending]
    return result


class StudioPreparationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.get("/internal/studio/preparation")
async def studio_preparation_preview(campaign_id: str, user_id: int,
                                    x_studio_key: str = Header(default=""),
                                    session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        return _preparation_snapshot(db, campaign_id)


@router.post("/internal/studio/preparation")
async def studio_prepare(data: StudioPreparationInput, campaign_id: str, user_id: int,
                         x_studio_key: str = Header(default=""),
                         session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        _studio_campaign(db, campaign_id)
        # Durable receipt in existing event storage. Never requeue on replay,
        # even if a worker has since produced an error or a ready draft.
        previous = db.execute(
            "SELECT campaign_id, info FROM campaign_event WHERE event='studio_prepare' AND recipient_id=?",
            (data.request_id,)).fetchone()
        if previous:
            receipt = json.loads(previous["info"])
            if previous["campaign_id"] != campaign_id or receipt["fingerprint"] != data.fingerprint:
                raise HTTPException(409, "Ключ уже использован для другого поручения")
            return {"campaign_id": campaign_id, "queued": receipt["queued"], "replayed": True}
        preview = _preparation_snapshot(db, campaign_id, include_ids=True)
        if (preview["status"] not in ("draft", "paused")
                or not 1 <= preview["eligible"] <= 25
                or preview["fingerprint"] != data.fingerprint):
            raise HTTPException(409, "Список или состояние изменились; требуется новое подтверждение")
        queued = _queue_preparation(db, campaign_id)
        if queued != len(preview["recipient_ids"]):
            raise HTTPException(409, "Список изменился; требуется новое подтверждение")
        for recipient_id in preview["recipient_ids"]:
            audit(db, campaign_id, "studio_prepare_recipient", recipient_id, data.request_id)
        audit(db, campaign_id, "studio_prepare", data.request_id,
              json.dumps({"fingerprint": data.fingerprint, "queued": queued}, separators=(",", ":")))
        return {"campaign_id": campaign_id, "queued": queued, "replayed": False}


@router.get("/internal/studio/preparation-progress")
async def studio_preparation_progress(campaign_id: str, request_id: str, user_id: int,
                                     x_studio_key: str = Header(default=""),
                                     session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    if not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise HTTPException(422, "Неверное поручение")
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        _studio_campaign(db, campaign_id)
        receipt = db.execute(
            "SELECT info FROM campaign_event WHERE campaign_id=? AND event='studio_prepare' AND recipient_id=?",
            (campaign_id, request_id)).fetchone()
        if receipt is None:
            return {"found": False}
        queued = json.loads(receipt["info"])["queued"]
        rows = db.execute("""
            SELECT r.status, COUNT(*) AS total FROM campaign_event e
            LEFT JOIN campaign_recipient r ON r.id=e.recipient_id AND r.campaign_id=e.campaign_id
            WHERE e.campaign_id=? AND e.event='studio_prepare_recipient' AND e.info=?
            GROUP BY r.status
        """, (campaign_id, request_id)).fetchall()
        counts = {row["status"] or "missing": row["total"] for row in rows}
        if sum(counts.values()) != queued:
            raise HTTPException(409, "Неполная запись поручения")
        return {"found": True, "campaign_id": campaign_id, "request_id": request_id,
                "queued": queued, "status_counts": counts}


@router.get("/internal/studio/preparation-campaigns")
async def studio_preparation_campaigns(user_id: int, x_studio_key: str = Header(default=""),
                                      session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        rows = db.execute("""
            SELECT c.id,c.name,c.status,COUNT(r.id) AS eligible
            FROM campaign c LEFT JOIN campaign_recipient r
              ON r.campaign_id=c.id AND r.status IN ('new','draft_error')
            WHERE c.company_id='' AND c.status IN ('draft','paused')
            GROUP BY c.id,c.name,c.status,c.updated_at
            ORDER BY c.updated_at DESC,c.id DESC LIMIT 20
        """).fetchall()
        return {"campaigns": [dict(row) for row in rows]}


def _draft_cohort(db, campaign_id, request_id):
    campaign_row = _studio_campaign(db, campaign_id)
    if not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise HTTPException(422, "Неверное поручение")
    receipt = db.execute(
        "SELECT info FROM campaign_event WHERE campaign_id=? AND event='studio_prepare' AND recipient_id=?",
        (campaign_id, request_id)).fetchone()
    if receipt is None:
        raise HTTPException(404, "Поручение не найдено")
    rows = db.execute("""
        SELECT r.id,r.company,r.status,r.subject,r.body
        FROM campaign_event e JOIN campaign_recipient r
          ON r.id=e.recipient_id AND r.campaign_id=e.campaign_id
        WHERE e.campaign_id=? AND e.event='studio_prepare_recipient' AND e.info=?
        AND r.status IN ('review','approved') AND r.subject!='' AND r.body!=''
        ORDER BY r.id LIMIT 26
    """, (campaign_id, request_id)).fetchall()
    if len(rows) > 25:
        raise HTTPException(409, "Некорректный состав поручения")
    return campaign_row, rows


def _draft_revision(campaign_id, request_id, campaign_status, row):
    return hashlib.sha256(json.dumps(
        [campaign_id, request_id, campaign_status, *list(row)],
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@router.get("/internal/studio/preparation-drafts")
async def studio_preparation_drafts(campaign_id: str, request_id: str, user_id: int,
                                   x_studio_key: str = Header(default=""),
                                   session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        c, rows = _draft_cohort(db, campaign_id, request_id)
        drafts = [{"id": r["id"], "company": r["company"][:160], "status": r["status"],
                   "subject": r["subject"], "body": r["body"],
                   "revision": _draft_revision(campaign_id, request_id, c["status"], r)}
                  for r in rows]
        return JSONResponse({"campaign_id": campaign_id, "request_id": request_id,
                             "editable": c["status"] in ("draft", "paused"), "drafts": drafts},
                            headers={"Cache-Control": "private, no-store"})


class StudioDraftEdit(EditedMessage):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    recipient_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_-]+$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/internal/studio/preparation-draft-edit")
async def studio_preparation_draft_edit(data: StudioDraftEdit, campaign_id: str,
                                       request_id: str, user_id: int,
                                       x_studio_key: str = Header(default=""),
                                       session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in data.subject):
        raise HTTPException(422, "Недопустимая тема")
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        c, rows = _draft_cohort(db, campaign_id, request_id)
        row = next((r for r in rows if r["id"] == data.recipient_id), None)
        if row is None:
            raise HTTPException(404, "Черновик не найден")
        if c["status"] not in ("draft", "paused") or not hmac.compare_digest(
                data.revision, _draft_revision(campaign_id, request_id, c["status"], row)):
            raise HTTPException(409, "Черновик изменился; загрузите актуальную версию")
        updated = db.execute(
            "UPDATE campaign_recipient SET subject=?,body=?,status='review',review_note=? "
            "WHERE campaign_id=? AND id=? AND status IN ('review','approved')",
            (data.subject, data.body, "Изменено владельцем; новая проверка ИИ не выполнялась",
             campaign_id, data.recipient_id))
        if updated.rowcount != 1:
            raise HTTPException(409, "Черновик изменился")
        audit(db, campaign_id, "edited", data.recipient_id)
        return JSONResponse({"saved": True, "status": "review"},
                            headers={"Cache-Control": "private, no-store"})


@router.patch("/{campaign_id}/recipients/{recipient_id}")
def edit_message(campaign_id: str, recipient_id: str, data: EditedMessage,
                 _=Depends(mail_owner)):
    if any(ord(c) < 32 for c in data.subject):
        raise HTTPException(422, "Недопустимая тема")
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        row = campaign(db, campaign_id)
        if row["status"] not in ("draft", "paused"):
            raise HTTPException(409, "Приостановите кампанию для редактирования")
        updated = db.execute(
            "UPDATE campaign_recipient SET subject=?,body=?,status='review' "
            "WHERE campaign_id=? AND id=? AND status IN ('review','approved')",
            (data.subject.strip(), data.body.strip(), campaign_id, recipient_id),
        )
        if updated.rowcount != 1:
            raise HTTPException(409, "Черновик ещё не готов")
        audit(db, campaign_id, "edited", recipient_id)
    return {"status": "review"}


def _approve_recipients(db, campaign_id: str, recipient_ids: list[str]):
    unique = list(dict.fromkeys(recipient_ids))
    placeholders = ",".join("?" for _ in unique)
    c = campaign(db, campaign_id)
    if c["status"] not in ("draft", "paused"):
        raise HTTPException(409, "Приостановите кампанию для согласования")
    rows = db.execute(
        "SELECT id FROM campaign_recipient WHERE campaign_id=? "
        "AND status='review' AND subject!='' AND body!='' "
        "AND id IN (" + placeholders + ")",
        (campaign_id, *unique),
    ).fetchall()
    if {row["id"] for row in rows} != set(unique):
        raise HTTPException(409, "Некоторые письма не готовы к согласованию")
    for rid in unique:
        db.execute("UPDATE campaign_recipient SET status='approved' WHERE id=?", (rid,))
        audit(db, campaign_id, "approved", rid)
    return len(unique)


class StudioDraftApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_-]+$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class StudioDraftBatchApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selections: list[StudioDraftApproval] = Field(min_length=1, max_length=25)


def _approve_studio_drafts(db, campaign_id, request_id, selections):
    db.execute("BEGIN IMMEDIATE")
    c, rows = _draft_cohort(db, campaign_id, request_id)
    by_id = {r["id"]: r for r in rows}
    ids = [item.recipient_id for item in selections]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Повторяющиеся письма")
    if c["status"] not in ("draft", "paused"):
        raise HTTPException(409, "Приостановите кампанию для согласования")
    for item in selections:
        row = by_id.get(item.recipient_id)
        if row is None:
            raise HTTPException(404, "Черновик не найден")
        if row["status"] != "review" or not hmac.compare_digest(
                item.revision, _draft_revision(campaign_id, request_id, c["status"], row)):
            raise HTTPException(409, "Черновик изменился; загрузите актуальную версию")
    return _approve_recipients(db, campaign_id, ids)


@router.post("/internal/studio/preparation-draft-approve")
async def studio_preparation_draft_approve(data: StudioDraftApproval, campaign_id: str,
                                           request_id: str, user_id: int,
                                           x_studio_key: str = Header(default=""),
                                           session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        _approve_studio_drafts(db, campaign_id, request_id, [data])
        return JSONResponse({"approved": True, "status": "approved"},
                            headers={"Cache-Control": "private, no-store"})


@router.post("/internal/studio/preparation-drafts-approve")
async def studio_preparation_drafts_approve(data: StudioDraftBatchApproval, campaign_id: str,
                                            request_id: str, user_id: int,
                                            x_studio_key: str = Header(default=""),
                                            session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        count = _approve_studio_drafts(db, campaign_id, request_id, data.selections)
        return JSONResponse({"approved": count, "status": "approved"},
                            headers={"Cache-Control": "private, no-store"})


@router.post("/{campaign_id}/approve")
def approve(campaign_id: str, selection: ReviewSelection, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        count = _approve_recipients(db, campaign_id, selection.recipient_ids)
    return {"approved": count}


def _launch_campaign(db, campaign_id, details):
    when = details.start_at
    if when and when.tzinfo is None:
        raise HTTPException(422, "Время должно включать часовой пояс")
    start_at = when.astimezone(timezone.utc).isoformat() if when else ""
    if not details.legal_basis_confirmed:
        raise HTTPException(422, "Подтвердите законное основание связи с выбранными адресатами")
    c = campaign(db, campaign_id)
    if c["status"] not in ("draft", "paused"):
        raise HTTPException(409, "Кампания уже запущена или завершена")
    if c["company_id"] and not sender_for_campaign(c["company_id"])[0]:
        raise HTTPException(409, "Для этой организации не подтверждён адрес отправителя. "
                            "Настройте SERVGO_MAIL_COMPANY_SENDERS на сервере")
    approved = db.execute(
        "SELECT count(*) FROM campaign_recipient WHERE campaign_id=? AND status='approved'",
        (campaign_id,),).fetchone()[0]
    if not approved:
        raise HTTPException(409, "Нет согласованных писем")
    db.execute("UPDATE campaign SET status='running',not_before=?,updated_at=? WHERE id=?",
               (start_at, utcnow(), campaign_id))
    audit(db, campaign_id, "legal_basis_confirmed_by_owner")
    audit(db, campaign_id, "launched", info=start_at)
    return {"status": "running", "approved": approved}


def _studio_launch_snapshot(db, campaign_id):
    c = _studio_campaign(db, campaign_id)
    rows = db.execute("""
        SELECT r.id,r.email,r.company,r.subject,r.body,r.status,
               EXISTS(SELECT 1 FROM campaign_exclusions x WHERE x.email=r.email) AS blocked
        FROM campaign_recipient r WHERE r.campaign_id=? ORDER BY r.id
    """, (campaign_id,)).fetchall()
    approved = [r for r in rows if r["status"] == "approved"]
    sender, _ = sender_for_campaign(c["company_id"])
    automation = automation_status(db)
    previously_launched = db.execute(
        "SELECT 1 FROM campaign_event WHERE campaign_id=? AND event='launched' LIMIT 1",
        (campaign_id,)).fetchone() is not None
    allowed = ("approved", "excluded") if c["status"] == "draft" else (
        "approved", "excluded", "accepted", "rejected", "unknown")
    eligible = ((c["status"] == "draft" or (c["status"] == "paused" and previously_launched))
                and 1 <= len(approved) <= 25
                and all(r["status"] in allowed for r in rows)
                and all(not r["blocked"] and r["subject"] and r["body"] for r in approved)
                and bool(sender) and automation["enabled"])
    fingerprint = hashlib.sha256(json.dumps(
        [campaign_id,c["status"],c["name"],c["objective"],c["updated_at"],
         c["min_interval_seconds"],c["not_before"],sender,automation["enabled"],[list(r) for r in rows]],
        ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    return {"campaign_id": campaign_id, "name": c["name"][:160], "status": c["status"],
            "approved": len(approved), "eligible": bool(eligible), "sender": sender,
            "automation_enabled": automation["enabled"], "worker_alive": automation["worker_alive"],
            "fingerprint": fingerprint,
            "recipients": [{"company":r["company"][:160],"email":r["email"],"subject":r["subject"]}
                           for r in approved[:25]]}


class StudioLaunchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_basis_confirmed: Literal[True]


@router.get("/internal/studio/launch-preview")
async def studio_launch_preview(campaign_id: str, user_id: int,
                                x_studio_key: str = Header(default=""),
                                session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        result = _studio_launch_snapshot(db, campaign_id)
        return JSONResponse(result,headers={"Cache-Control":"private, no-store"})


@router.post("/internal/studio/launch")
async def studio_launch(data: StudioLaunchInput, campaign_id: str, user_id: int,
                        x_studio_key: str = Header(default=""),
                        session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        _studio_campaign(db, campaign_id)
        previous = db.execute(
            "SELECT campaign_id,info FROM campaign_event WHERE event='studio_launch' AND recipient_id=?",
            (data.request_id,)).fetchone()
        if previous:
            receipt = json.loads(previous["info"])
            if previous["campaign_id"] != campaign_id or receipt["fingerprint"] != data.fingerprint:
                raise HTTPException(409,"Ключ уже использован для другого поручения")
            return {"campaign_id":campaign_id,"request_id":data.request_id,"approved":receipt["approved"],"launched":True}
        preview = _studio_launch_snapshot(db,campaign_id)
        if not preview["eligible"] or not hmac.compare_digest(preview["fingerprint"],data.fingerprint):
            raise HTTPException(409,"Состав, отправитель или состояние изменились; требуется новое подтверждение")
        c = _studio_campaign(db,campaign_id)
        # Resume preserves the original scheduling restriction and terminal recipient states.
        when = datetime.fromisoformat(c["not_before"]) if c["status"] == "paused" and c["not_before"] else None
        result = _launch_campaign(db,campaign_id,CampaignLaunch(start_at=when,legal_basis_confirmed=True))
        audit(db,campaign_id,"studio_launch",data.request_id,
              json.dumps({"fingerprint":data.fingerprint,"approved":result["approved"]},separators=(",",":")))
        return {"campaign_id":campaign_id,"request_id":data.request_id,"approved":result["approved"],"launched":True}


@router.get("/internal/studio/launch-result")
async def studio_launch_result(campaign_id: str, request_id: str, user_id: int,
                               x_studio_key: str = Header(default=""),
                               session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    if not re.fullmatch(r"[0-9a-f]{32}",request_id):
        raise HTTPException(422,"Неверное поручение")
    with db_open() as db:
        initialize(db)
        _studio_campaign(db,campaign_id)
        previous = db.execute(
            "SELECT info FROM campaign_event WHERE campaign_id=? AND event='studio_launch' AND recipient_id=?",
            (campaign_id,request_id)).fetchone()
        if not previous:
            return {"found":False,"campaign_id":campaign_id,"request_id":request_id}
        return {"found":True,"campaign_id":campaign_id,"request_id":request_id,
                "approved":json.loads(previous["info"])["approved"],"launched":True}


@router.post("/{campaign_id}/launch")
def launch(campaign_id: str, details: CampaignLaunch, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        return _launch_campaign(db,campaign_id,details)


def _pause_campaign(db, campaign_id):
    c = campaign(db, campaign_id)
    if c["status"] != "running":
        raise HTTPException(409, "Кампания не запущена")
    db.execute("UPDATE campaign SET status='paused',updated_at=? WHERE id=?",
               (utcnow(), campaign_id))
    audit(db, campaign_id, "paused")
    return {"status": "paused"}


def _pause_revision(c):
    return hashlib.sha256(json.dumps([c["id"],c["status"],c["updated_at"]],
                                    separators=(",",":")).encode()).hexdigest()


@router.get("/internal/studio/campaigns")
async def studio_campaigns(user_id: int, query: str = "", page: int = 1,
                           x_studio_key: str = Header(default=""),
                           session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id,x_studio_key,session)
    if not 1 <= page <= 10000 or len(query) > 160:
        raise HTTPException(422,"Неверные параметры списка")
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        rows = db.execute("""
            SELECT c.id,c.name,c.status,COUNT(r.id) AS total,
                   COUNT(CASE WHEN r.status='approved' THEN 1 END) AS approved
            FROM campaign c LEFT JOIN campaign_recipient r ON r.campaign_id=c.id
            WHERE c.company_id='' AND instr(lower(c.name),lower(?))>0
            GROUP BY c.id,c.name,c.status,c.updated_at
            ORDER BY c.updated_at DESC,c.id DESC LIMIT 11 OFFSET ?
        """,(query.strip(),(page-1)*10)).fetchall()
        # SQLite lower() only handles ASCII; use Python casefold for non-ASCII queries.
        if query and not query.isascii():
            all_rows = db.execute("""
                SELECT c.id,c.name,c.status,COUNT(r.id) AS total,
                       COUNT(CASE WHEN r.status='approved' THEN 1 END) AS approved
                FROM campaign c LEFT JOIN campaign_recipient r ON r.campaign_id=c.id
                WHERE c.company_id=''
                GROUP BY c.id,c.name,c.status,c.updated_at
                ORDER BY c.updated_at DESC,c.id DESC
            """).fetchall()
            matches = [r for r in all_rows if query.strip().casefold() in r["name"].casefold()]
            rows = matches[(page-1)*10:page*10+1]
        return JSONResponse({"page":page,"has_more":len(rows)>10,
            "campaigns":[{**dict(r),"name":r["name"][:160]} for r in rows[:10]]},
            headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/campaign-context")
async def studio_campaign_context(campaign_id: str, user_id: int, page: int = 1,
                                   x_studio_key: str = Header(default=""),
                                   session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id,x_studio_key,session)
    if not 1 <= page <= 10000:
        raise HTTPException(422,"Неверная страница")
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        c = _studio_campaign(db,campaign_id)
        rows = db.execute("""
            SELECT recipient_id,info,occurred_at FROM campaign_event
            WHERE campaign_id=? AND event='studio_prepare'
            ORDER BY occurred_at DESC,id DESC LIMIT 11 OFFSET ?
        """,(campaign_id,(page-1)*10)).fetchall()
        cohorts = []
        for row in rows[:10]:
            rid = row["recipient_id"]
            if not isinstance(rid,str) or not re.fullmatch(r"[0-9a-f]{32}",rid):
                raise HTTPException(409,"Некорректная квитанция подготовки")
            queued = json.loads(row["info"])["queued"]
            if type(queued) is not int or not 1 <= queued <= 25:
                raise HTTPException(409,"Некорректная квитанция подготовки")
            cohorts.append({"request_id":rid,"queued":queued,"created_at":row["occurred_at"]})
        pending = db.execute("SELECT count(*) FROM campaign_recipient WHERE campaign_id=? "
                             "AND status IN ('new','draft_error')",(campaign_id,)).fetchone()[0]
        return JSONResponse({"campaign_id":campaign_id,"name":c["name"][:160],"status":c["status"],
            "pending":pending,"page":page,"has_more":len(rows)>10,"preparations":cohorts},
            headers={"Cache-Control":"private, no-store"})


@router.get("/internal/studio/campaign-status")
async def studio_campaign_status(campaign_id: str, user_id: int,
                                 x_studio_key: str = Header(default=""),
                                 session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id, x_studio_key, session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN")
        c = _studio_campaign(db,campaign_id)
        state = automation_status(db)
        return JSONResponse({"campaign_id":campaign_id,"name":c["name"][:160],
            "status":c["status"],"not_before":c["not_before"],"revision":_pause_revision(c),
            "automation_enabled":state["enabled"],"worker_alive":state["worker_alive"],
            **summary(db,campaign_id)},headers={"Cache-Control":"private, no-store"})


class StudioPauseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/internal/studio/campaign-pause")
async def studio_campaign_pause(data: StudioPauseInput, campaign_id: str, user_id: int,
                                x_studio_key: str = Header(default=""),
                                session: AsyncSession = Depends(get_db)):
    await _studio_owner(user_id,x_studio_key,session)
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        c = _studio_campaign(db,campaign_id)
        if not hmac.compare_digest(data.revision,_pause_revision(c)):
            raise HTTPException(409,"Состояние кампании изменилось; обновите данные")
        result = _pause_campaign(db,campaign_id)
        return {"campaign_id":campaign_id,**result}


@router.post("/{campaign_id}/pause")
def pause(campaign_id: str, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        return _pause_campaign(db,campaign_id)


@router.post("/{campaign_id}/finish")
def finish(campaign_id: str, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        c = campaign(db, campaign_id)
        if c["status"] not in ("draft", "running", "paused"):
            raise HTTPException(409, "Кампания уже закрыта")
        db.execute("UPDATE campaign SET status='finished',updated_at=? WHERE id=?",
                   (utcnow(), campaign_id))
        audit(db, campaign_id, "finished")
    return {"status": "finished"}


@router.post("/{campaign_id}/recipients/{recipient_id}/exclude")
def exclude(campaign_id: str, recipient_id: str, _=Depends(mail_owner)):
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        item = db.execute(
            "SELECT email FROM campaign_recipient WHERE campaign_id=? AND id=?",
            (campaign_id, recipient_id),
        ).fetchone()
        if not item:
            raise HTTPException(404, "Адресат не найден")
        db.execute("INSERT OR REPLACE INTO campaign_exclusions VALUES (?,?,?)",
                   (item["email"], "owner", utcnow()))
        db.execute(
            "UPDATE campaign_recipient SET status='excluded' "
            "WHERE email=? AND status IN "
            "('new','research_queued','researching','draft_error','review','approved')",
            (item["email"],),
        )
        audit(db, campaign_id, "excluded", recipient_id)
    return {"excluded": True}
