"""Release only the merged admin-schedule routes before switching the frontend.

No schema changes, no model calls, no booking writes. Keep the existing Growth
voice key, never export it from the server. Fail closed on unexpected live
source or key configuration; restore only the files touched on failure.
"""
from __future__ import annotations

import hashlib
import inspect
import os
from pathlib import Path
import shlex
import subprocess
import time

from scripts.deploy_business_creation_and_reminders import ROOT, WEB_SERVICE, connect, put, run, wait_web_ready
from scripts.servgo_unified_api_release import read

MAIN = "web/api/main.py"
ROUTE = "web/api/routes/admin_voice.py"
BOOKING_POLICY_FILES = ("database/booking_safety.py", "web/api/routes/studio_schedule.py")
REGISTRATION = b"from .routes import admin_voice\napp.include_router(admin_voice.router)\n"
DROPIN = "/etc/systemd/system/booking-web-api.service.d/voice-schedule.conf"
HANDOFF = "/opt/ai_growth_os/deploy/voice_api_key.env"
DROPIN_DATA = ("[Service]\nEnvironmentFile=" + HANDOFF + "\n").encode()


def plan_main(current: bytes, desired: bytes) -> bytes:
    if desired.count(REGISTRATION) != 1:
        raise ValueError("Unexpected candidate route registration")
    if current == desired:
        return current
    if current != desired.replace(REGISTRATION, b"", 1):
        raise ValueError("Unexpected live API main.py; do not overwrite")
    return desired


def reviewed_route_versions(root: Path, desired: bytes, path: str = ROUTE) -> tuple[bytes, ...]:
    """Only exact route versions in the checked-out release's first-parent history.

    The production workflow checks out a main push with fetch-depth: 0.
    Do not fetch arbitrary branches, use timestamps, or accept edited live code.
    """
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root)

    if git("show", "HEAD:" + path) != desired:
        raise RuntimeError("Voice release candidate differs from checked-out commit")
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise RuntimeError("Full release history required")
    revisions = git("log", "--first-parent", "--format=%H", "HEAD", "--", path).decode("ascii").splitlines()
    # Ignore commits deleting the route; every other entry must be read exactly.
    versions = []
    for revision in revisions:
        if git("ls-tree", revision, "--", path):
            versions.append(git("show", revision + ":" + path))
    if desired not in versions:
        raise RuntimeError("Voice candidate missing from release history")
    return tuple(dict.fromkeys(versions))


def plan_route(current: bytes | None, desired: bytes, reviewed: tuple[bytes, ...]) -> bytes:
    if desired not in reviewed:
        raise ValueError("Unreviewed voice route candidate")
    if current is None or current == desired or current in reviewed:
        return desired
    raise ValueError("Unrecognized live voice route; refusing overwrite")


def remote_probe(require_running_voice: bool, require_booking_routes: bool) -> None:
    """Executed on the existing server; print only fixed status markers."""
    import json
    import os
    from pathlib import Path
    import re
    import stat
    import subprocess
    import urllib.error
    import urllib.request

    pid = subprocess.check_output(
        ["systemctl", "show", "-p", "MainPID", "--value", "booking-web-api.service"], text=True
    ).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError("Booking API process not running")
    env = dict(item.split(b"=", 1) for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if b"=" in item)
    studio = env.get(b"STUDIO_INTERNAL_KEY", b"").decode("ascii")
    current_voice = env.get(b"VOICE_API_KEY", b"").decode("ascii")
    handoff = Path("/opt/ai_growth_os/deploy/voice_api_key.env")
    info = handoff.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError("Unexpected voice handoff owner or mode")
    raw = handoff.read_text(encoding="ascii")
    match = re.fullmatch(r"VOICE_API_KEY=([A-Za-z0-9_=-]{32,512})\n?", raw)
    if not match or len(studio) < 32:
        raise RuntimeError("Missing or invalid service key configuration")
    voice = match.group(1)
    if current_voice and current_voice != voice:
        raise RuntimeError("Existing running voice key differs; refusing rotation")
    if require_running_voice and current_voice != voice:
        raise RuntimeError("Voice key not present in the running Booking API")
    print("booking_voice_key_loaded=" + str(current_voice == voice).lower(), flush=True)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def call(origin, path, *, post=False, header=None):
        headers = {"Accept": "application/json", "Cache-Control": "no-store"}
        if header is not None:
            headers[header[0]] = header[1]
        data = b"{}" if post else None
        if post:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(origin + path, data=data, headers=headers)
        try:
            response = opener.open(request, timeout=12)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            # Reject SPA fallback, redirects and proxy errors. No body is logged.
            return response.status, response.headers.get_content_type()

    # With a valid service key the deliberately invalid request reaches input
    # validation; with no key it must be rejected before reaching any handler.
    # No audio, user, business, command or confirmation is supplied.
    for path, header in (
        ("/studio/voice/service/dictate", ("X-Voice-Key", voice)),
        ("/studio/admin-schedule/service/messages", ("X-Studio-Key", studio)),
        ("/studio/admin-schedule/service/confirm", ("X-Studio-Key", studio)),
        ("/studio/admin-schedule/service/state", ("X-Studio-Key", studio)),
    ):
        anonymous = call("https://servgo.ru", path, post=True)
        invalid = call("https://servgo.ru", path, post=True, header=header)
        print(f"growth_route={path} anonymous={anonymous[0]} invalid_authenticated={invalid[0]}", flush=True)
        if anonymous != (401, "application/json") or invalid != (422, "application/json"):
            raise RuntimeError("Growth service route or key not ready")
    if require_booking_routes:
        for origin, prefix in (("http://127.0.0.1:8000", ""), ("https://servgo.ru", "/api")):
            for path, post in (
                ("/admin/schedule/voice/capability?business_id=0", False),
                ("/admin/schedule/voice/dictate?business_id=0", True),
                ("/admin/schedule/dispatch/messages?business_id=0", True),
                ("/admin/schedule/dispatch/confirm?business_id=0", True),
                ("/admin/schedule/dispatch/state?business_id=0", True),
            ):
                status, mime = call(origin, prefix + path, post=post)
                print(f"booking_route={prefix + path.split('?')[0]} anonymous={status}", flush=True)
                if status not in (401, 403) or mime != "application/json":
                    raise RuntimeError("Booking route not deployed or not protected")
    print("admin_voice_transport_probe=ok", flush=True)


def probe(client, *, running: bool, routes: bool):
    source = inspect.getsource(remote_probe) + f"\ntry:\n    remote_probe({running!r}, {routes!r})\nexcept Exception as error:\n    print('probe_failed=' + type(error).__name__, flush=True)\n    raise SystemExit(1) from None\n"
    _, stdout, _ = client.exec_command("python3 -c " + shlex.quote(source), timeout=200)
    for line in stdout:
        print(line.rstrip(), flush=True)
    if stdout.channel.recv_exit_status():
        raise RuntimeError("Admin voice transport preflight failed")


def verify_mcp_socket(client):
    if run(client, "systemctl is-active servgo-booking-mcp.socket") != "active":
        raise RuntimeError("Private Booking MCP socket not active")
    status = run(client, "curl -sS --max-time 20 --unix-socket /run/servgo-booking-mcp/mcp.sock -o /dev/null -w '%{http_code}' http://127.0.0.1:8091/mcp", timeout=30)
    if status != "401":
        raise RuntimeError("Private Booking MCP authorization probe failed")
    print("admin_booking_policy_mcp_probe=ok", flush=True)


def release():
    root = Path(__file__).resolve().parents[1]
    main = (root / MAIN).read_bytes()
    route = (root / ROUTE).read_bytes()
    compile(main, MAIN, "exec")
    compile(route, ROUTE, "exec")
    reviewed = reviewed_route_versions(root, route)
    policy = {path: (root / path).read_bytes() for path in BOOKING_POLICY_FILES}
    policy_versions = {path: reviewed_route_versions(root, data, path) for path, data in policy.items()}
    for path, data in policy.items():
        compile(data, path, "exec")
    password = os.environ.get("SERVGO_PASSWORD", "")
    if not password:
        raise RuntimeError("Missing SSH credential")
    apply = os.environ.get("APPLY", "false").lower() == "true"
    with connect(password) as client:
        with client.open_sftp() as sftp:
            paths = [ROOT + "/" + MAIN, ROOT + "/" + ROUTE, DROPIN, *[ROOT + "/" + p for p in BOOKING_POLICY_FILES]]
            old = {path: read(sftp, path) for path in paths}
            if old[paths[0]] is None:
                raise RuntimeError("Production API main.py missing")
            live_route = old[paths[1]]
            print("admin_voice_route_live_sha256=" + (hashlib.sha256(live_route).hexdigest() if live_route is not None else "absent"),
                  "candidate_sha256=" + hashlib.sha256(route).hexdigest(),
                  "reviewed_versions=" + str(len(reviewed)), flush=True)
            if old[DROPIN] not in (None, DROPIN_DATA):
                raise RuntimeError("Unexpected existing voice systemd drop-in; refusing overwrite")
            desired = dict(zip(paths[:3], [plan_main(old[paths[0]], main),
                                           plan_route(live_route, route, reviewed), DROPIN_DATA]))
            for path, data in policy.items():
                remote = ROOT + "/" + path
                live = old[remote]
                if live is None:
                    raise RuntimeError("Missing existing booking policy dependency: " + path)
                desired[remote] = plan_route(live, data, policy_versions[path])
                print("admin_booking_policy_file=" + path + " change=" + str(live != data).lower(), flush=True)
            if run(client, "systemctl is-active " + WEB_SERVICE) != "active":
                raise RuntimeError("Booking API inactive")
            wait_web_ready(client)
            probe(client, running=False, routes=False)
            changes = [path for path in paths if old[path] != desired[path]]
            print("admin_voice_release_changes=" + str(len(changes)), flush=True)
            if not apply:
                print("admin_voice_preflight=ok production_untouched=true")
                return
            backup = ROOT + "/.admin-voice-backups/" + str(time.time_ns())
            changed = []
            try:
                if changes:
                    run(client, "install -d -m 0700 " + shlex.quote(backup))
                for i, path in enumerate(paths):
                    if path not in changes:
                        continue
                    if read(sftp, path) != old[path]:
                        raise RuntimeError("Live file changed after preflight")
                    if old[path] is not None:
                        backup_path = backup + "/" + str(i)
                        run(client, "cp -p -- " + shlex.quote(path) + " " + shlex.quote(backup_path))
                        if read(sftp, backup_path) != old[path] or read(sftp, path) != old[path]:
                            raise RuntimeError("Voice backup or live file changed after preflight")
                    mode = sftp.stat(path).st_mode & 0o777 if old[path] is not None else (0o644 if path != DROPIN else 0o600)
                    changed.append(path)
                    put(sftp, path, desired[path], mode)
                    if read(sftp, path) != desired[path]:
                        raise RuntimeError("Release verification mismatch")
                if changes:
                    run(client, "cd " + shlex.quote(ROOT) + " && ./venv/bin/python -m py_compile " + " ".join((MAIN, ROUTE, *BOOKING_POLICY_FILES)))
                    if DROPIN in changes:
                        run(client, "systemctl daemon-reload")
                    run(client, "systemctl restart " + WEB_SERVICE, timeout=70)
                    wait_web_ready(client)
                probe(client, running=True, routes=True)
                if any(ROOT + "/" + path in changes for path in BOOKING_POLICY_FILES):
                    # The private MCP service is PartOf the Booking API unit.
                    # Verify its protected socket after the coordinated restart.
                    verify_mcp_socket(client)
                print("admin_voice_api_release=ok", flush=True)
            except Exception:
                if changed:
                    for path in reversed(changed):
                        if old[path] is None:
                            run(client, "rm -f -- " + shlex.quote(path))
                        else:
                            run(client, "cp -p -- " + shlex.quote(backup + "/" + str(paths.index(path))) + " " + shlex.quote(path))
                    if DROPIN in changed:
                        run(client, "systemctl daemon-reload")
                    run(client, "systemctl restart " + WEB_SERVICE, timeout=70)
                    wait_web_ready(client)
                    if any(ROOT + "/" + path in changed for path in BOOKING_POLICY_FILES):
                        verify_mcp_socket(client)
                    print("admin_voice_api_rollback=ok", flush=True)
                raise


if __name__ == "__main__":
    release()
