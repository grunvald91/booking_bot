"""Single-instance ServGo Mail worker, safe across interruptions."""
from __future__ import annotations

import asyncio
import fcntl
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .mail_campaign_analytics import scan_replies
from .mail_pwa_push import notify_mail_replies
from .mail_campaign_dispatch import dispatch_one
from .mail_campaign_research import prepare_one
from .mail_campaign_store import (
    HEARTBEAT_KEY, audit, automation_enabled, initialize, put_setting,
)
from .owner_mail import db_open
from .mail_company_search import _plan_owner_allowed, recover_plan_jobs, run_plan_one


def recover_stalled(*, worker_restart: bool = False) -> int:
    """A previously reserved SMTP message is never retried automatically."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with db_open() as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        # The process lock is held before startup recovery: no earlier worker
        # can still own a reservation, regardless of its age.
        stuck = db.execute("""
            SELECT id,campaign_id,status FROM campaign_recipient
            WHERE status IN ('sending','researching') AND (? OR reserved_at<?)
        """, (worker_restart, cutoff)).fetchall()
        for row in stuck:
            next_status = "unknown" if row["status"] == "sending" else "draft_error"
            db.execute("UPDATE campaign_recipient SET status=? WHERE id=?",
                       (next_status, row["id"]))
            audit(db, row["campaign_id"], "recovered_" + next_status, row["id"])
        return len(stuck)


def heartbeat() -> bool:
    """Record that the worker is alive; return the owner's sending switch."""
    with db_open() as db:
        initialize(db)
        put_setting(db, HEARTBEAT_KEY, "alive")
        return automation_enabled(db)


async def tick() -> bool:
    """One worker pass: prepare a draft, otherwise send one message if switched on."""
    sending_on = heartbeat()
    if await prepare_one():
        return True
    # Drafts are still prepared for review; nothing is sent while switched off.
    return await dispatch_one() if sending_on else False


async def verify_owner_api() -> None:
    """Prove this worker can authenticate, without authorizing or executing a plan."""
    while True:
        try:
            # The existing API must deny synthetic user zero even with a valid key.
            if await _plan_owner_allowed(0) is False:
                print("mail_worker_owner_api=verified", flush=True)
                return
        except Exception:
            pass  # No credentials or response details in the service journal.
        await asyncio.sleep(15)


async def plan_loop() -> None:
    """Independent coroutine under the same worker's single-instance lock."""
    recover_plan_jobs()
    while True:
        try:
            did_work = await run_plan_one()
        except Exception:
            # Only this coroutine can own a running plan. Recover a reservation
            # even if persisting its outcome failed; never recover SMTP here.
            await asyncio.sleep(15)
            recover_plan_jobs()
            continue
        if not did_work:
            await asyncio.sleep(8)


async def check_replies() -> int:
    # scan_replies counts newly committed correlations only, not the current
    # inbox size. A later scan will not resend the same reply notification.
    matched = await asyncio.to_thread(scan_replies)
    if matched > 0:
        try:
            await notify_mail_replies(matched)
        except Exception as exc:
            logging.getLogger(__name__).warning("Mail reply push failed: %s", type(exc).__name__)
    return matched


async def loop() -> None:
    root = Path(os.getenv("SERVGO_MAIL_DATA_DIR", "/var/lib/servgo-owner-mail"))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = root / "campaign-worker.lock"
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("ServGo Mail worker already running")
        recover_stalled(worker_restart=True)
        planner = asyncio.create_task(plan_loop())
        owner_probe = asyncio.create_task(verify_owner_api())
        last_check = 0.0
        try:
            while True:
                # A failed planner must not disappear silently.
                if planner.done():
                    planner.result()
                    raise RuntimeError("Mail planner stopped")
                did_work = False
                try:
                    did_work = await tick()
                except Exception:
                    await asyncio.sleep(15)

                instant = asyncio.get_running_loop().time()
                if instant - last_check >= 600:
                    last_check = instant
                    try:
                        await check_replies()
                    except Exception as exc:
                        logging.getLogger(__name__).warning('Mail reply scan failed: %s', type(exc).__name__)
                if not did_work:
                    await asyncio.sleep(8)
        finally:
            planner.cancel()
            owner_probe.cancel()
            await asyncio.gather(planner, owner_probe, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(loop())
