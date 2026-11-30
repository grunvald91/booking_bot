#!/usr/bin/env python3
"""Narrow, reversible canonical onboarding submit route. No actual applicant data."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

SITE = Path("/etc/nginx/sites-enabled/webapp")
ANCHOR = "    location = /blog { proxy_pass http://127.0.0.1:8080;"
MARK = "# SERVGO_ONBOARDING_SUBMIT_BEGIN"
END = "# SERVGO_ONBOARDING_SUBMIT_END"
PATH = "/api/landing/connect-request?onboarding=submit"
EXPECTED = "Подтвердите согласие на передачу данных ServGo"
SNIPPET = """
    # SERVGO_ONBOARDING_SUBMIT_BEGIN
    location = /api/landing/connect-request {
        if ($request_method != POST) { return 405; }
        if ($args != "onboarding=submit") { return 404; }
        if ($http_origin != "https://servgo.ru") { return 403; }
        client_max_body_size 128k;
        proxy_pass http://127.0.0.1:8080;
        proxy_intercept_errors off;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Cookie "";
        proxy_set_header Authorization "";
        proxy_connect_timeout 3s;
        proxy_read_timeout 60s;
        add_header Cache-Control "no-store" always;
    }
    # SERVGO_ONBOARDING_SUBMIT_END

"""


def candidate(content: str) -> str:
    if content.count(ANCHOR) != 1 or len(re.findall(r"server_name\s+servgo\.ru(?:\s|;)", content)) != 2:
        raise RuntimeError("Unexpected canonical vhost; refusing edit")
    if MARK in content or END in content:
        if content.count(MARK) == content.count(END) == 1 and SNIPPET in content:
            return content
        raise RuntimeError("Existing onboarding marker differs; refusing edit")
    if re.search(r"location\s+(?:=\s+|\^~\s+)?/api/landing/connect-request(?:\s|/|\{)", content):
        raise RuntimeError("Existing onboarding route; manual review required")
    return content.replace(ANCHOR, SNIPPET + ANCHOR, 1)


def run(*args):
    return subprocess.run(args, capture_output=True, timeout=30, check=True).stdout


def probe(url, *, local_tls=False, method="POST", expected=400):
    args = ["curl", "-sS", "--noproxy", "*", "--max-time", "15",
            "-X", method, "-H", "Origin: https://servgo.ru",
            "-H", "Content-Type: application/json", "-w", "\n%{http_code}", url]
    if method == "POST":
        args += ["--data-binary", "{}"]
    if local_tls:
        args += ["--resolve", "servgo.ru:443:127.0.0.1"]
    body, status = run(*args).rsplit(b"\n", 1)
    if int(status) != expected:
        raise RuntimeError("Onboarding validation probe unexpected HTTP " + status.decode())
    if expected == 400 and json.loads(body).get("error") != EXPECTED:
        raise RuntimeError("Unexpected upstream validation response")


def atomic_write(path, data, original_stat):
    fd, tmp = tempfile.mkstemp(prefix=".onboarding-nginx-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(tmp, stat.S_IMODE(original_stat.st_mode))
        os.chown(tmp, original_stat.st_uid, original_stat.st_gid)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def smoke():
    probe("https://servgo.ru" + PATH, local_tls=True)
    probe("https://servgo.ru" + PATH, local_tls=True, method="GET", expected=405)
    probe("https://servgo.ru/api/landing/connect-request?onboarding=view", local_tls=True, expected=404)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"inspect", "apply"}:
        raise RuntimeError("Expected inspect or apply")
    with open("/run/lock/servgo-onboarding-nginx.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = SITE.resolve(strict=True)
        original = path.read_bytes()
        original_stat = path.stat()
        revised = candidate(original.decode("utf-8")).encode("utf-8")
        run("nginx", "-t")
        # Validate the existing handler before making a configuration change.
        probe("http://127.0.0.1:8080" + PATH)
        if revised == original:
            smoke()
            print("ONBOARDING_GATEWAY=ALREADY_ACTIVE")
            return
        if sys.argv[1] == "inspect":
            print("ONBOARDING_GATEWAY=PREFLIGHT_OK")
            return
        backup_dir = Path("/opt/booking_bot/backups/onboarding-nginx")
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup = backup_dir / ("webapp-" + str(time.time_ns()))
        shutil.copy2(path, backup)
        if backup.read_bytes() != original or path.read_bytes() != original:
            raise RuntimeError("Configuration changed during preflight")
        changed = False
        try:
            changed = True
            atomic_write(path, revised, original_stat)
            run("nginx", "-t")
            run("systemctl", "reload", "nginx")
            for attempt in range(6):
                try:
                    smoke()
                    break
                except Exception:
                    if attempt == 5:
                        raise
                    time.sleep(2)
            print("ONBOARDING_GATEWAY=DEPLOYED")
        except Exception:
            if changed:
                if path.read_bytes() not in {original, revised}:
                    raise RuntimeError("Concurrent nginx change; refusing blind rollback")
                atomic_write(path, original, original_stat)
                run("nginx", "-t")
                run("systemctl", "reload", "nginx")
                print("ONBOARDING_GATEWAY=ROLLED_BACK")
            raise


if __name__ == "__main__":
    main()
