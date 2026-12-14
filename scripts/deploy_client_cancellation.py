"""Guarded release of the three client cancellation adapters and shared code.

Preflight reads production only. APPLY=true is used exclusively by the main
deployment workflow after review. No database migration or live booking write.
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
BASE_REF = "0d8839d28596679bcd272437fc69c4295bfdea6c"
EXISTING = (
    "database/crud.py",
    "web/api/routes/client.py",
    "bot/handlers/client.py",
    "webapp/server.py",
)
NEW = ("database/client_cancellation_policy.py", "database/client_cancellation.py")
FILES = NEW + EXISTING
SERVICES = (WEB_SERVICE, BOT_SERVICE)


def baseline(path):
    return subprocess.check_output(["git", "show", f"{BASE_REF}:{path}"], cwd=REPO)


def classify_file(path, current, old, target):
    if current == target:
        return "skip"
    if path in NEW and current is None:
        return "create"
    if path in EXISTING and current is not None and current == old:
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
        if code != "401":
            raise RuntimeError(f"Unauthenticated cancellation route {port} returned {code}, expected 401")


def verify_backend(client, since):
    assert_services(client)
    if not bot_polling_healthy(client, since):
        raise RuntimeError("Bot did not start polling cleanly")
    verify_routes(client)


def release(client, sftp, targets, old, *, apply=False):
    assert_services(client)
    current = {path: read_remote(sftp, path) for path in FILES}
    plan = {path: classify_file(path, current[path], old.get(path), targets[path]) for path in FILES}
    for path, action in plan.items():
        print(f"{path}: {action}")
    todo = [path for path in FILES if plan[path] != "skip"]
    # Existing shared helpers must be present before any service is stopped.
    for dependency in ("database/booking_changes.py", "bot/services/notification_events.py"):
        if read_remote(sftp, dependency) is None:
            raise RuntimeError(f"Missing production dependency: {dependency}")
    verify_routes(client)
    if not apply:
        print(f"preflight_ok=yes; would_deploy={len(todo)}; production_untouched=yes")
        return
    if not todo:
        print("client_cancellation_already_deployed=yes")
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
        run(client, "systemctl stop " + " ".join(SERVICES), timeout=90)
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
                          "bot.handlers.client, webapp.server"), 60)
        since = server_now(client)
        run(client, "systemctl start " + " ".join(SERVICES), timeout=90)
        verify_backend(client, since)
        print("client_cancellation_deployed=yes; web_api_health=200; bot_polling=yes; unauthenticated_routes=401")
    except Exception:
        if stopping:
            try:
                run(client, "systemctl stop " + " ".join(SERVICES), timeout=90)
                for path in modified:
                    run(client, "cp -p " + shlex.quote(backups[path]) + " " + shlex.quote(ROOT + "/" + path))
                for path in created:
                    run(client, "rm -f " + shlex.quote(ROOT + "/" + path))
                since = server_now(client)
                run(client, "systemctl start " + " ".join(SERVICES), timeout=90)
                verify_backend(client, since)
                print("client_cancellation_rolled_back=yes")
            except Exception:
                print("client_cancellation_rollback_incomplete=yes")
        raise


def main():
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Missing GitHub SSH secret")
    apply = os.environ.get("APPLY", "false").lower() == "true"
    if apply and os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Production apply requires main")
    targets = {path: (REPO / path).read_bytes() for path in FILES}
    old = {path: baseline(path) for path in EXISTING}
    client = connect(password)
    try:
        sftp = client.open_sftp()
        try:
            release(client, sftp, targets, old, apply=apply)
        finally:
            sftp.close()
    finally:
        client.close()


if __name__ == "__main__":
    main()
