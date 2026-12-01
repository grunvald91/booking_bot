"""One bounded production Mail smoke: real lookup and draft preparation; never send."""
from __future__ import annotations

import inspect
import shlex
import time

import paramiko

from scripts.release_yandex_mail import connect


def remote_smoke():
    import hashlib
    import json
    import re
    import subprocess
    import time
    import urllib.error
    import urllib.parse
    import urllib.request
    from pathlib import Path

    # Fixed identities make a rerun inspect the same test, not buy another search.
    def identity(part):
        return hashlib.sha256(("servgo-mail-live-smoke-20261130-v1:" + part).encode()).hexdigest()[:32]

    job_id, campaign_id, preparation_id = (identity(part) for part in ("search", "campaign", "prepare"))
    api = "http://127.0.0.1:8000"
    pid = subprocess.check_output(
        ["systemctl", "show", "-p", "MainPID", "--value", "booking-web-api.service"], text=True
    ).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError("API process unavailable")
    env = dict(item.split(b"=", 1) for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if b"=" in item)
    key = env.get(b"STUDIO_INTERNAL_KEY", b"").decode()
    owner = env.get(b"SERVGO_MAIL_OWNER_USER_ID", b"").decode()
    if len(key) < 32 or not owner.isascii() or not owner.isdecimal() or int(owner) <= 0:
        raise RuntimeError("Configured Studio key or owner ID unavailable")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    search = "/owner-mail/api/company-search/internal/studio/"
    campaign = "/owner-mail/api/campaigns/internal/studio/"

    def call(path, params=None, data=None, timeout=15, *, authorized=True):
        query = urllib.parse.urlencode({"user_id": owner, **(params or {})})
        headers = {"Accept": "application/json"}
        if authorized:
            headers["X-Studio-Key"] = key
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(api + path + "?" + query, headers=headers,
                                     data=json.dumps(data).encode() if data is not None else None)
        try:
            with opener.open(req, timeout=timeout) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as error:
            return error.code, None

    def require(path, params=None, data=None, timeout=15):
        code, value = call(path, params, data, timeout)
        if code != 200 or not isinstance(value, dict):
            raise RuntimeError("Unexpected HTTP " + str(code) + " at " + path.rsplit("/", 1)[-1])
        return value

    def progress():
        value = require(search + "progress", {"job_id": job_id})
        if value.get("available") is not True:
            raise RuntimeError("Search progress unavailable")
        return value.get("job")

    def check_counts(job):
        counts = {k: job.get(k) for k in ("found", "with_email", "fit", "ready")}
        if any(type(v) is not int or v < 0 for v in counts.values()):
            raise RuntimeError("Invalid search counters")
        return counts

    print("smoke_job=" + job_id + " smoke_campaign=" + campaign_id, flush=True)
    status = require("/owner-mail/internal/studio/status")
    if status.get("allowed") is not True:
        raise RuntimeError("Owner authorization denied")
    code, _ = call(search + "auto-plan", data={"want": 1}, authorized=False)
    if code != 403:
        raise RuntimeError("Auto-plan must reject unauthorized access")
    print("owner_access=ok unauthorized_plan=blocked", flush=True)

    job = progress()
    if job is None:
        # Respect any existing owner's search; never stop or replace it.
        latest = require(search + "progress")
        if not latest.get("available") or (latest.get("job") or {}).get("status") == "running":
            raise RuntimeError("Another search is running or progress is unavailable")
        # Reuse the same durable plan after CI observation ends; never cancel or recreate it.
        plan_id = job_id
        plan = require(search + "auto-plan", {"request_id": plan_id},
                       data={"city": "Сочи", "provider": "exa", "want": 1})
        # Observe at least the next scheduled 15-minute retry plus a network
        # attempt. This is only a CI observation budget, not a plan deadline.
        initial_due = plan.get("next_attempt")
        deadline = time.monotonic() + 1260
        next_report = 0.0
        while plan.get("status") in ("queued", "running", "waiting_model") and time.monotonic() < deadline:
            if plan.get("plan_id") != plan_id or plan.get("starts_search") is not False:
                raise RuntimeError("Exact queued plan not confirmed")
            trace = plan.get("model_trace")
            if (plan.get("status") == "waiting_model" and plan.get("next_attempt") != initial_due
                    and isinstance(trace, dict) and trace.get("dependency_error")):
                break
            if time.monotonic() >= next_report:
                print("smoke_observing=plan", flush=True)
                next_report = time.monotonic() + 60
            time.sleep(10)
            plan = require(search + "auto-plan", {"plan_id": plan_id})
        state = plan.get("status")
        if plan.get("plan_id") != plan_id:
            raise RuntimeError("Exact plan not confirmed")
        # Report only the bounded diagnostic fields of the exact authorized plan.
        reason = plan.get("reason")
        if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,80}", reason):
            print("plan_reason=" + reason, flush=True)
        due = plan.get("next_attempt")
        if type(due) in (float, int) and 0 <= due <= 4102444800:
            print("plan_next_attempt_epoch=" + str(due), flush=True)
        trace = plan.get("model_trace")
        if isinstance(trace, dict):
            for field in ("stage", "dependency_error", "source", "model", "outcome"):
                value = trace.get(field)
                if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", value):
                    print("plan_" + field + "=" + value, flush=True)
            chain = trace.get("chain")
            if isinstance(chain, list) and len(chain) <= 16 and all(
                    isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", model)
                    for model in chain):
                print("plan_chain=" + ",".join(chain), flush=True)
            elapsed = trace.get("elapsed_seconds")
            if type(elapsed) in (float, int) and 0 <= elapsed <= 86400:
                print("plan_elapsed_seconds=" + str(elapsed), flush=True)
        if state != "ready":
            print("auto_plan_status=" + (state if state in ("queued", "running", "waiting_model", "needs_input", "provider_unavailable", "model_unavailable") else "unexpected"), flush=True)
            raise RuntimeError("Plan not ready during observation; saved plan was not cancelled")
        steps = plan.get("steps")
        if (plan.get("starts_search") is not False or plan.get("want") != 1
                or not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict)):
            raise RuntimeError("Unexpected bounded plan")
        step = steps[0]
        niche = step.get("niche")
        if (not isinstance(niche, str) or not 2 <= len(niche) <= 100
                or step.get("city") != "Сочи" or step.get("provider") != "exa"
                or type(step.get("want")) is not int or step["want"] != 1):
            raise RuntimeError("Plan changed explicit smoke constraints")
        print("auto_plan=ready provider=exa requested=1", flush=True)
        started = require(search + "start", data={"niche": niche, "city": "Сочи", "provider": "exa",
                          "want": 1, "request_id": job_id}, timeout=80)
        if started.get("id") != job_id:
            raise RuntimeError("Search identity not confirmed; do not retry blindly")
        print("search_start=confirmed", flush=True)
    else:
        print("search_reused=yes", flush=True)

    deadline = time.monotonic() + 420
    next_report = 0.0
    while time.monotonic() < deadline:
        job = progress()
        if not isinstance(job, dict) or job.get("id") != job_id or job.get("provider") != "exa" or job.get("want") != 1:
            raise RuntimeError("Exact search record not confirmed")
        state = job.get("status")
        if state != "running":
            break
        if time.monotonic() >= next_report:
            print("smoke_observing=search", flush=True)
            next_report = time.monotonic() + 60
        time.sleep(10)
    else:
        raise RuntimeError("Search still running; inspect exact existing job, do not start another")
    if state not in ("done", "interrupted", "error", "blocked", "cancelled"):
        raise RuntimeError("Unknown search status")
    counts = check_counts(job)
    print("search_status=" + state + " " + " ".join(f"{k}={v}" for k, v in counts.items()), flush=True)
    if state != "done":
        raise RuntimeError("Live search did not complete")
    receipt = require(search + "campaign-result", {"job_id": job_id, "campaign_id": campaign_id})
    if receipt.get("found") is not True:
        if not 1 <= counts["ready"] <= 3:
            raise RuntimeError("No suitable unimported contact or unexpected batch size; no draft campaign created")
        name = "Контроль Mail 30.11.2026 — НЕ ОТПРАВЛЯТЬ"
        objective = "Проверить индивидуальное предложение ServGo об онлайн-записи и маркетинге. Только черновик для проверки, без рассылки."
        preview = require(search + "campaign-preview", {"job_id": job_id, "name": name, "objective": objective})
        fp = preview.get("fingerprint")
        if (preview.get("job_id") != job_id or type(preview.get("selected")) is not int
                or not 1 <= preview["selected"] <= 3
                or not isinstance(fp, str) or not re.fullmatch(r"[0-9a-f]{64}", fp)):
            raise RuntimeError("Unexpected import preview")
        receipt = require(search + "campaign-create", {"job_id": job_id},
                          {"request_id": campaign_id, "fingerprint": fp, "name": name, "objective": objective})
    if receipt.get("campaign_id") != campaign_id or receipt.get("job_id") != job_id:
        raise RuntimeError("Exact campaign not confirmed")
    added = receipt.get("added")
    if type(added) is not int or not 1 <= added <= 3:
        raise RuntimeError("Unexpected import count")
    print("draft_campaign=created_or_reused recipients=" + str(added), flush=True)

    params = {"campaign_id": campaign_id, "request_id": preparation_id}
    prep = require(campaign + "preparation-progress", params)
    if prep.get("found") is not True:
        preview = require(campaign + "preparation", {"campaign_id": campaign_id})
        fp = preview.get("fingerprint")
        if (preview.get("campaign_id") != campaign_id or preview.get("status") != "draft"
                or preview.get("eligible") != added or not isinstance(fp, str)
                or not re.fullmatch(r"[0-9a-f]{64}", fp)):
            raise RuntimeError("Campaign is not in expected unsent draft state")
        queued = require(campaign + "preparation", {"campaign_id": campaign_id},
                         {"request_id": preparation_id, "fingerprint": fp})
        if queued.get("campaign_id") != campaign_id or queued.get("queued") != added:
            raise RuntimeError("Draft preparation not confirmed")
    deadline = time.monotonic() + 420
    next_report = 0.0
    while time.monotonic() < deadline:
        prep = require(campaign + "preparation-progress", params)
        statuses = prep.get("status_counts")
        if (prep.get("found") is not True or prep.get("campaign_id") != campaign_id
                or prep.get("request_id") != preparation_id or prep.get("queued") != added
                or not isinstance(statuses, dict)
                or any(type(v) is not int or v < 0 for v in statuses.values())
                or sum(statuses.values()) != added):
            raise RuntimeError("Invalid exact preparation progress")
        if not any(statuses.get(k, 0) for k in ("research_queued", "researching")):
            break
        if time.monotonic() >= next_report:
            print("smoke_observing=drafts", flush=True)
            next_report = time.monotonic() + 60
        time.sleep(10)
    else:
        raise RuntimeError("Draft preparation still running; inspect existing campaign")
    print("draft_review=" + str(statuses.get("review", 0)) + " draft_error=" + str(statuses.get("draft_error", 0)), flush=True)
    # Inspect only this cohort, with no address or text emitted. Never approve, launch, send,
    # or change global automation. Worker dispatch requires approved + running.
    import sqlite3
    from contextlib import closing
    root = Path(env.get(b"SERVGO_MAIL_DATA_DIR", b"/var/lib/servgo-owner-mail").decode())
    with closing(sqlite3.connect((root / "mail.sqlite").resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        campaign_state = db.execute("SELECT status FROM campaign WHERE id=?", (campaign_id,)).fetchone()
        attempts = db.execute("SELECT count(*) FROM campaign_event WHERE campaign_id=? AND event='send_attempt'", (campaign_id,)).fetchone()[0]
        verified = db.execute("SELECT count(*) FROM campaign_recipient WHERE campaign_id=? AND status='review' AND length(subject)>=3 AND length(body)>=30", (campaign_id,)).fetchone()[0]
    if campaign_state != ("draft",) or attempts != 0:
        raise RuntimeError("Unexpected campaign state or send attempt")
    print("campaign_state=draft send_attempts=0 reviewed_nonempty_drafts=" + str(verified), flush=True)
    if verified != added or statuses != {"review": added}:
        raise RuntimeError("Not all drafts passed the critic")
    print("mail_live_smoke=success", flush=True)


def remote_entry():
    """Serialize observations of this exact smoke; never interrupt another observer."""
    import fcntl
    import os
    import stat

    # This lock is for the test only, not the live campaign worker or its queue.
    fd = os.open("/run/lock/servgo-mail-live-smoke-20261130.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise RuntimeError("Unexpected smoke lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("smoke_observer=busy", flush=True)
            raise SystemExit(75) from None
        remote_smoke()
    finally:
        os.close(fd)


def observe(source, *, budget=2400):
    """Retry ambiguous transport loss only; never retry a confirmed test failure."""
    deadline = time.monotonic() + budget
    reconnects = 0
    while time.monotonic() < deadline:
        # connect() retains the existing host pin and authentication checks.
        # An authentication failure is not a resumable transport interruption.
        with connect() as ssh:
            transport = ssh.get_transport()
            if transport is None or not transport.is_active():
                raise RuntimeError("Authenticated SSH transport unavailable")
            transport.set_keepalive(30)
            completed, busy, code = False, False, None
            try:
                _, stdout, _ = ssh.exec_command("python3 -c " + shlex.quote(source),
                                               timeout=max(1, int(deadline - time.monotonic())))
                for line in stdout:
                    message = line.rstrip()
                    print(message, flush=True)
                    completed |= message == "mail_live_smoke=success"
                    busy |= message == "smoke_observer=busy"
                code = stdout.channel.recv_exit_status()
            except (OSError, EOFError, paramiko.SSHException):
                # The remote result is unknown. A new observation will use the
                # same IDs and will not acquire the lock until the old one exits.
                code = None
        if code == 0:
            if not completed:
                raise RuntimeError("Live Mail smoke ended without success marker")
            return
        if code == 75 and busy:
            print("smoke_reconnect_wait=previous_observer", flush=True)
        elif code is None or code == -1:
            reconnects += 1
            if reconnects > 3:
                raise RuntimeError("SSH observation interrupted repeatedly; saved plan was not cancelled")
            print("smoke_reconnect=" + str(reconnects), flush=True)
        else:
            raise RuntimeError("Live Mail smoke did not fully pass")
        time.sleep(min(15, max(0, deadline - time.monotonic())))
    raise RuntimeError("Observation budget ended; saved plan was not cancelled")


def main():
    source = inspect.getsource(remote_smoke) + "\n" + inspect.getsource(remote_entry) + """
try:
    remote_entry()
except Exception as error:
    print(str(error) if type(error) is RuntimeError else type(error).__name__, flush=True)
    raise SystemExit(1) from None
"""
    observe(source)


if __name__ == "__main__":
    main()
