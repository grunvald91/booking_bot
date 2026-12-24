"""Guarded release of durable cancellation notifications.

Preflight reads production only. APPLY=true is used exclusively by the main
deployment workflow after review. Additive outbox tables only; no booking write.
"""
from __future__ import annotations

import errno
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.deploy_business_creation_and_reminders import (  # noqa: E402
    ROOT, WEB_SERVICE, BOT_SERVICE, connect, put, run,
    wait_web_ready, server_now, bot_polling_healthy,
)

REPO = Path(__file__).resolve().parents[1]
BASE_REF = "fa97bdff94c71c27d927bce15d621fac66f0f3cd"
EXISTING = ("database/client_cancellation_policy.py", "database/client_cancellation.py",
            "bot/main.py", "bot/services/scheduler.py", "webapp/server.py")
NEW = (
    "database/client_cancellation_outbox.py",
    "bot/services/cancellation_notification_plan.py",
    "bot/services/cancellation_notification_worker.py",
)
FILES = NEW + EXISTING
SERVICES = (WEB_SERVICE, BOT_SERVICE)
ORDERING_PATH = "/etc/systemd/system/booking-bot.service.d/90-graceful-ordering.conf"
ORDERING_DEPENDENCIES = ("postgresql@16-main.service", "redis-server.service")
ORDERING = (
    "# BookingBot must stop before its database and FSM storage.\n"
    "[Unit]\n"
    "After=postgresql@16-main.service redis-server.service\n"
).encode()
MIGRATION = """
import asyncio
from database.database import engine
from database.client_cancellation_outbox import create_outbox_tables
async def main():
    async with engine.begin() as conn:
        await create_outbox_tables(conn)
    await engine.dispose()
asyncio.run(main())
print('cancellation_outbox_schema_ready=yes')
"""


def baseline(path, ref):
    # The first rollout uses the pinned old main; subsequent releases use the
    # actual previous main commit. A missing file differs from a missing ref.
    subprocess.check_call(["git", "cat-file", "-e", f"{ref}^{{commit}}"], cwd=REPO)
    if not subprocess.check_output(["git", "ls-tree", "--name-only", ref, "--", path], cwd=REPO):
        return None
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=REPO)


def classify_file(path, current, old, target):
    if current == target:
        return "skip"
    if path in NEW and current is None and old is None:
        return "create"
    if current is not None and current == old:
        return "deploy"
    raise RuntimeError(f"Production drift: {path}; refusing to overwrite")


def read_remote(sftp, path):
    try:
        with sftp.open(ROOT + "/" + path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        raise


def ordering_preflight(client, sftp):
    for service in ORDERING_DEPENDENCIES:
        if run(client, "systemctl show -p LoadState --value " + service) != "loaded":
            raise RuntimeError(f"Missing ordering dependency: {service}")
    try:
        with sftp.open(ORDERING_PATH, "rb") as handle:
            current = handle.read()
    except OSError as exc:
        if exc.errno != errno.ENOENT:
            raise
        current = None
    if current not in (None, ORDERING):
        raise RuntimeError("Unexpected existing BookingBot ordering drop-in")
    return current


def install_ordering(client, sftp, current):
    # This file is an independent, narrowly scoped systemd ordering fix.
    # After= reverses the order on stop when both units are in the transaction;
    # no dependency is started or stopped by installing the drop-in.
    changed = False
    try:
        if ordering_preflight(client, sftp) != current:
            raise RuntimeError("BookingBot ordering changed since preflight")
        if current is None:
            put(sftp, ORDERING_PATH, ORDERING, 0o644)
            changed = True
        run(client, "systemctl daemon-reload", 60)
        after = run(client, "systemctl show -p After --value " + BOT_SERVICE).split()
        if not set(ORDERING_DEPENDENCIES).issubset(after):
            raise RuntimeError("BookingBot systemd ordering not loaded")
        with sftp.open(ORDERING_PATH, "rb") as handle:
            if handle.read() != ORDERING:
                raise RuntimeError("BookingBot ordering readback mismatch")
        print("booking_bot_shutdown_ordering=verified")
    except Exception:
        if changed:
            run(client, "rm -f " + shlex.quote(ORDERING_PATH))
            run(client, "systemctl daemon-reload", 60)
        raise


def assert_services(client):
    for service in SERVICES:
        if run(client, "systemctl is-active " + service) != "active":
            raise RuntimeError(f"{service} is not active")


def verify_routes(client):
    wait_web_ready(client)
    for port, route in (
        (8000, "/bookings/0/cancel"),
        (8080, "/api/client/booking/0/cancel"),
    ):
        code = run(client, "curl -sS --max-time 5 -X POST -o /dev/null "
                   "-w '%{http_code}' " + shlex.quote(f"http://127.0.0.1:{port}{route}"))
        expected = ("401", "410") if port == 8080 else ("401",)
        if code not in expected:
            raise RuntimeError(f"Unauthenticated cancellation route {port} returned {code}, expected {expected}")


def verify_public_routes(client):
    # The legacy process is also the public site/media/onboarding service.
    for path in ("/", "/beauty", "/robots.txt"):
        code = run(client, "curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "
                   + shlex.quote("http://127.0.0.1:8080" + path))
        if code != "200":
            raise RuntimeError(f"Shared public route {path} returned {code}")
    # Prove the canonical PWA is not served by the legacy redirect.
    for path in ("/login", "/admin/schedule", "/admin/analytics", "/book/1"):
        code = run(client, "curl -sS --max-time 10 --resolve servgo.ru:443:127.0.0.1 "
                   "-o /dev/null -w '%{http_code}' " + shlex.quote("https://servgo.ru" + path))
        if code != "200":
            raise RuntimeError(f"Canonical PWA route {path} returned {code}")


def verify_legacy_retired(client):
    for method, path in (
        ("POST", "/api/client/booking/0/cancel"),
        ("POST", "/api/admin/booking"),
        ("GET", "/api/calendar"),
        ("GET", "/api/client/photo"),
    ):
        code = run(client, "curl -sS --max-time 5 -X " + method + " -o /dev/null "
                   "-w '%{http_code}' " + shlex.quote("http://127.0.0.1:8080" + path))
        if code != "410":
            raise RuntimeError(f"Legacy route {path} returned {code}, expected 410")
    for path, target in (("/calendar", "/admin/schedule"), ("/analytics", "/admin/analytics"),
                         ("/book?business_id=1", "/book/1?business_id=1")):
        result = run(client, "curl -sS --max-time 5 -o /dev/null -w '%{http_code} %{redirect_url}' "
                     + shlex.quote("http://127.0.0.1:8080" + path))
        if result != "302 https://servgo.ru" + target:
            raise RuntimeError(f"Legacy redirect {path} not canonical")


def verify_backend(client, since):
    assert_services(client)
    if not bot_polling_healthy(client, since):
        raise RuntimeError("Bot did not start polling cleanly")
    verify_routes(client)


def verify_worker(client, since):
    # Poll the new worker's successful database/queue pass, not just bot polling.
    for _ in range(20):
        log = run(client, "journalctl -u " + BOT_SERVICE + " --since " + shlex.quote(since)
                  + " --no-pager -o cat || true")
        ready = log.rfind("Cancellation outbox worker ready")
        failed = log.rfind("Cancellation outbox worker failed:")
        if ready >= 0 and ready > failed:
            return
        time.sleep(2)
    raise RuntimeError("Cancellation outbox worker did not report readiness")


def release(client, sftp, targets, old, *, apply=False):
    assert_services(client)
    current = {path: read_remote(sftp, path) for path in FILES}
    plan = {path: classify_file(path, current[path], old.get(path), targets[path]) for path in FILES}
    for path, action in plan.items():
        print(f"{path}: {action}")
    todo = [path for path in FILES if plan[path] != "skip"]
    # Existing shared helpers must be present before any service is stopped.
    for dependency in ("database/booking_changes.py", "bot/services/notification_events.py",
                       "bot/services/webpush.py", "bot/services/push_binding.py",
                       "bot/services/push_routes.py", "database/database.py"):
        if read_remote(sftp, dependency) is None:
            raise RuntimeError(f"Missing production dependency: {dependency}")
    verify_routes(client)
    verify_public_routes(client)
    if not apply:
        print(f"preflight_ok=yes; would_deploy={len(todo)}; production_untouched=yes")
        return
    if not todo:
        # Idempotent schema verification even if files already match.
        run(client, "cd " + ROOT + " && ./venv/bin/python -c " + shlex.quote(MIGRATION), 60)
        verify_legacy_retired(client)
        since = run(client, "systemctl show -p ActiveEnterTimestamp --value " + BOT_SERVICE)
        if not since:
            raise RuntimeError("Cannot determine running bot activation time")
        verify_worker(client, since)
        print("client_cancellation_outbox_already_deployed=yes; outbox_worker_ready=yes; legacy_booking_api=410")
        return

    stamp = str(time.time_ns())
    backups = {}
    modified = []
    created = []
    stopping = False
    try:
        # Keep both old entrypoints offline during replacement and rollback.
        # Backups and an exact recheck precede the stop.
        for path in todo:
            target = ROOT + "/" + path
            if read_remote(sftp, path) != current[path]:
                raise RuntimeError(f"Production changed during preflight: {path}")
            if plan[path] == "deploy":
                backup = target + ".bak.clientcancel." + stamp
                run(client, "cp -p " + shlex.quote(target) + " " + shlex.quote(backup))
                backups[path] = backup
        stopping = True
        run(client, "systemctl stop " + " ".join(SERVICES), timeout=115)
        for path in todo:
            if read_remote(sftp, path) != current[path]:
                raise RuntimeError(f"Production changed before upload: {path}")
        for path in todo:
            target = ROOT + "/" + path
            if plan[path] == "create":
                created.append(path)
                mode = 0o644
            else:
                mode = sftp.stat(target).st_mode & 0o777
                modified.append(path)
            put(sftp, target, targets[path], mode)
        for path in FILES:
            if read_remote(sftp, path) != targets[path]:
                raise RuntimeError(f"Upload verification failed: {path}")
        run(client, "cd " + ROOT + " && ./venv/bin/python -m py_compile "
            + " ".join(shlex.quote(path) for path in FILES))
        run(client, "cd " + ROOT + " && ./venv/bin/python -c "
            + shlex.quote("import database.client_cancellation, web.api.routes.client, "
                          "bot.handlers.client, webapp.server, bot.services.scheduler"), 60)
        # Both services are stopped. Additive migration is intentionally never
        # dropped on rollback: any persisted events must survive future recovery.
        print(run(client, "cd " + ROOT + " && ./venv/bin/python -c " + shlex.quote(MIGRATION), 60))
        since = server_now(client)
        run(client, "systemctl start " + " ".join(SERVICES), timeout=90)
        verify_backend(client, since)
        verify_worker(client, since)
        verify_legacy_retired(client)
        verify_public_routes(client)
        print("client_cancellation_outbox_deployed=yes; web_api_health=200; bot_polling=yes; outbox_worker_ready=yes; legacy_booking_api=410; public_routes=200")
    except Exception:
        if stopping:
            try:
                run(client, "systemctl stop " + " ".join(SERVICES), timeout=115)
                for path in modified:
                    run(client, "cp -p " + shlex.quote(backups[path]) + " " + shlex.quote(ROOT + "/" + path))
                for path in created:
                    run(client, "rm -f " + shlex.quote(ROOT + "/" + path))
                since = server_now(client)
                run(client, "systemctl start " + " ".join(SERVICES), timeout=90)
                verify_backend(client, since)
                print("client_cancellation_outbox_rolled_back=yes")
            except Exception:
                print("client_cancellation_outbox_rollback_incomplete=yes")
        raise


def main():
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Missing GitHub SSH secret")
    apply = os.environ.get("APPLY", "false").lower() == "true"
    if apply and os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Production apply requires main")
    targets = {path: (REPO / path).read_bytes() for path in FILES}
    base = os.environ.get("OUTBOX_BASE_REF") or BASE_REF
    old = {path: baseline(path, base) for path in FILES}
    client = connect(password)
    try:
        sftp = client.open_sftp()
        try:
            ordering = ordering_preflight(client, sftp)
            release(client, sftp, targets, old, apply=apply)
            if apply:
                install_ordering(client, sftp, ordering)
            else:
                print("booking_bot_shutdown_ordering_preflight=verified; production_untouched=yes")
        finally:
            sftp.close()
    finally:
        client.close()


if __name__ == "__main__":
    main()
