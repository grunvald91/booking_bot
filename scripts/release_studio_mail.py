"""Deploy the reviewed BookingBot Mail files from main to production."""
from __future__ import annotations

import base64
import inspect
import json
import os
import shlex
import subprocess
from pathlib import Path

from scripts.release_yandex_mail import HOST, ROOT, SERVICE, connect

MAIL_PATHS = tuple(
    "web/api/routes/" + name + ".py" for name in (
        "mail_campaign_analytics", "mail_campaign_api", "mail_campaign_dispatch",
        "mail_campaign_research", "mail_campaign_review", "mail_campaign_store",
        "mail_campaign_unsubscribe", "mail_campaign_worker", "mail_company_search", "owner_mail",
    )
)
WORKFLOW = ".github/workflows/servgo-studio-mail-release.yml"
SCRIPT = "scripts/release_studio_mail.py"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).splitlines()


def release_files(revision):
    files = {}
    for path in MAIL_PATHS:
        source = Path(path).read_bytes()
        compile(source, path, "exec")
        commits = git("log", "--first-parent", "--format=%H", revision, "--", path)
        blobs = git("rev-parse", *(f"{commit}:{path}" for commit in commits))
        files[path] = {
            "source": base64.b64encode(source).decode("ascii"),
            "known_blobs": sorted(set(blobs)),
        }
    return files


def remote_worker_handoff(apply, *, handoff_path="/opt/ai_growth_os/deploy/servgo_sso.env",
                          dropin_path="/etc/systemd/system/servgo-mail-worker.service.d/99-servgo-studio-internal.conf"):
    """Use the existing systemd handoff without reading, copying or logging secret values."""
    import os
    import stat
    import subprocess
    import tempfile
    from pathlib import Path

    handoff = Path(handoff_path)
    dropin = Path(dropin_path)
    worker = "servgo-mail-worker.service"
    api = "booking-web-api.service"

    def command(*args):
        result = subprocess.run(args, timeout=60, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError("Worker handoff service check failed: " + args[1])
        return result.stdout.strip()

    def sources(unit):
        return command("systemctl", "show", "--property=EnvironmentFiles", "--value", unit).split()

    command("systemctl", "is-active", api)
    command("systemctl", "is-active", worker)
    info = handoff.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError("Studio handoff must be a root-only regular file")
    if str(handoff) not in sources(api):
        raise RuntimeError("Booking API does not use the expected Studio handoff")
    # The worker needs the internal service key, not the SSO ticket-signing key.
    desired = ("[Service]\nEnvironmentFile=" + str(handoff) +
               "\nUnsetEnvironment=STUDIO_SSO_SECRET\n").encode()
    existing = None
    if dropin.exists() or dropin.is_symlink():
        previous = dropin.lstat()
        if not stat.S_ISREG(previous.st_mode) or previous.st_uid != 0 or previous.st_mode & 0o022:
            raise RuntimeError("Unexpected worker drop-in file")
        existing = dropin.read_bytes()
        if existing != desired:
            raise RuntimeError("Worker handoff drop-in differs from reviewed configuration")
    print("mail_worker_handoff=" + ("configured" if existing is not None else "missing_dropin"), flush=True)
    if not apply:
        return
    if existing is not None and str(handoff) in sources(worker):
        print("mail_worker_handoff_loaded=yes", flush=True)
        return
    created = False
    try:
        if existing is None:
            dropin.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dropin.parent, prefix=".studio-internal-", delete=False) as handle:
                staged = Path(handle.name)
                try:
                    handle.write(desired)
                    handle.flush()
                    os.fchmod(handle.fileno(), 0o644)
                    os.fsync(handle.fileno())
                    # Never overwrite an unexpected file created concurrently.
                    os.link(staged, dropin)
                    created = True
                finally:
                    staged.unlink(missing_ok=True)
        command("systemctl", "daemon-reload")
        if str(handoff) not in sources(worker):
            raise RuntimeError("Worker handoff not loaded by systemd")
        command("systemctl", "restart", worker)
        command("systemctl", "is-active", worker)
        print("mail_worker_handoff_loaded=yes", flush=True)
    except BaseException:
        if created:
            dropin.unlink()
            command("systemctl", "daemon-reload")
            command("systemctl", "restart", worker)
            command("systemctl", "is-active", worker)
            print("mail_worker_handoff_rolled_back=yes", flush=True)
        raise


def remote_rollout(configure_worker=None):
    """Run on the pinned host. Only status, source hashes and counts leave it."""
    import base64
    import fcntl
    import hashlib
    import json
    import os
    import shutil
    import stat
    import subprocess
    import sys
    import tempfile
    import time
    import urllib.error
    import urllib.request
    from pathlib import Path

    release = json.load(sys.stdin)
    root = Path(release["root"])
    api = release["service"]
    worker = "servgo-mail-worker.service"
    base = "http://127.0.0.1:8000"
    paths = {
        "/owner-mail/internal/studio/status": "get",
        "/owner-mail/api/campaigns/internal/studio/campaigns": "get",
        "/owner-mail/api/campaigns/internal/studio/campaign-context": "get",
        "/owner-mail/api/company-search/internal/studio/resume-preview": "get",
        "/owner-mail/api/company-search/internal/studio/resume": "post",
        "/owner-mail/api/company-search/internal/studio/auto-plan": ("get", "post"),
    }

    def command(*args):
        result = subprocess.run(args, cwd=root, timeout=60, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"Server command failed: {Path(args[0]).name} {args[1]}")
        return result.stdout.strip()

    def request(path, headers=None, *, timeout=5):
        req = urllib.request.Request(base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, b""
        except OSError:
            return 0, b""

    def wait_health():
        for _ in range(30):
            if request("/health")[0] == 200:
                return
            time.sleep(2)
        raise RuntimeError("BookingBot API health check failed")

    def wait_openapi():
        # /health is cheap, while the first OpenAPI generation can be expensive.
        # Retry transient failures only. A successful response must still prove
        # that every required route exists; no check is bypassed.
        retryable = {0, 408, 425, 429, 500, 502, 503, 504}
        for attempt in range(6):
            code, response = request("/openapi.json", timeout=20)
            print(f"mail_openapi_attempt={attempt + 1} status={code}", flush=True)
            if code == 200:
                return json.loads(response)["paths"]
            if code not in retryable or attempt == 5:
                raise RuntimeError(f"BookingBot OpenAPI unavailable (status={code})")
            time.sleep(3)

    def check_routes():
        schema = wait_openapi()
        for path, method in paths.items():
            required = (method,) if isinstance(method, str) else method
            if not all(item in schema.get(path, {}) for item in required):
                raise RuntimeError(f"Mail route missing: {path}")

        pid = command("systemctl", "show", "-p", "MainPID", "--value", api)
        entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        env = dict(entry.split(b"=", 1) for entry in entries if b"=" in entry)
        key = env.get(b"STUDIO_INTERNAL_KEY", b"").decode()
        for path in ("/owner-mail/internal/studio/status",
                     "/owner-mail/api/campaigns/internal/studio/campaigns"):
            if request(path + "?user_id=0")[0] != 403:
                raise RuntimeError(f"Mail route did not reject anonymous access: {path}")
        status = "/owner-mail/internal/studio/status?user_id=0"
        code, body = request(status, {"X-Studio-Key": key})
        if code != 200 or json.loads(body).get("allowed") is not False:
            raise RuntimeError("BookingBot rejected its configured Studio key")
        owner_id = env.get(b"SERVGO_MAIL_OWNER_USER_ID", b"").decode()
        if owner_id.isascii() and owner_id.isdecimal() and int(owner_id) > 0:
            headers = {"X-Studio-Key": key}
            query = "?query=__servgo_release_smoke__&user_id=" + owner_id
            code, body = request("/owner-mail/api/campaigns/internal/studio/campaigns" + query, headers)
            if code != 200 or "campaigns" not in json.loads(body):
                raise RuntimeError("Authenticated read-only Mail campaign check failed")
            print("mail_owner_read_check=ok", flush=True)
        print("mail_api_health=200 mail_routes=verified studio_key=verified", flush=True)

    def put(path, data, old):
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".studio-mail-", delete=False) as handle:
            staged = Path(handle.name)
            try:
                handle.write(data)
                handle.flush()
                os.fchown(handle.fileno(), old.st_uid, old.st_gid)
                os.fchmod(handle.fileno(), stat.S_IMODE(old.st_mode))
                os.fsync(handle.fileno())
                os.replace(staged, path)
            finally:
                staged.unlink(missing_ok=True)

    def files_to_change():
        todo = {}
        drift = []
        for rel, target in release["files"].items():
            path = root / rel
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError(f"Expected a regular Mail source file: {rel}")
            previous = path.read_bytes()
            intended = base64.b64decode(target["source"], validate=True)
            if previous == intended:
                continue
            blob = hashlib.sha1(f"blob {len(previous)}\0".encode() + previous).hexdigest()
            if blob not in target["known_blobs"]:
                drift.append(rel)
                print(f"unrecognized_source {rel} git_blob={blob}", flush=True)
                continue
            compile(intended, rel, "exec")
            todo[path] = (info, intended)
        if drift:
            raise RuntimeError("Production Mail source differs from reviewed Git history")
        return todo

    def rollout():
        command("systemctl", "is-active", api, worker)
        if request("/health")[0] != 200:
            raise RuntimeError("BookingBot is unhealthy before the Mail release")
        todo = files_to_change()
        print("mail_files_to_change=" + str(len(todo)), flush=True)
        if not release["apply"]:
            print("mail_preflight=ok", flush=True)
            return
        if not todo:
            check_routes()
            if configure_worker is not None:
                configure_worker(True)
            print("mail_release_applied=" + release["revision"], flush=True)
            return

        # The Mail worker now imports the durable planning implementation.
        api_only = {"mail_campaign_review.py"}
        units = (api,) if all(path.name in api_only for path in todo) else (api, worker)
        backup = Path(tempfile.mkdtemp(prefix=".studio-mail-backup-", dir=root))
        for path in todo:
            shutil.copy2(path, backup / path.name)
        changed = []
        try:
            for path, (info, source) in todo.items():
                changed.append(path)
                # Remove timestamp-based bytecode, including same-size rapid releases.
                for cached in (path.parent / "__pycache__").glob(path.stem + ".*.pyc"):
                    cached.unlink()
                put(path, source, info)
            command("systemctl", "restart", *units)
            wait_health()
            command("systemctl", "is-active", api, worker)
            check_routes()
            if any(path.read_bytes() != source for path, (_, source) in todo.items()):
                raise RuntimeError("Mail file verification failed after restart")
            if configure_worker is not None:
                configure_worker(True)
            print("mail_release_applied=" + release["revision"], flush=True)
        except BaseException:
            for path in changed:
                for cached in (path.parent / "__pycache__").glob(path.stem + ".*.pyc"):
                    cached.unlink()
                put(path, (backup / path.name).read_bytes(), todo[path][0])
            command("systemctl", "restart", *units)
            wait_health()
            command("systemctl", "is-active", api, worker)
            print("mail_release_rolled_back=yes", flush=True)
            raise

    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if configure_worker is not None:
            configure_worker(False)
        rollout()
    finally:
        os.close(lock)


def main():
    revision, = git("rev-parse", "HEAD")
    git("fetch", "--no-tags", "origin", "main")
    diff = subprocess.run(
        ["git", "diff", "--quiet", revision, "FETCH_HEAD", "--", *MAIL_PATHS, WORKFLOW, SCRIPT],
        check=False,
    )
    if diff.returncode == 1:
        print("Superseded by a newer Mail release on main")
        return
    diff.check_returncode()
    payload = {
        "revision": revision,
        "root": ROOT,
        "service": SERVICE,
        "apply": os.environ.get("APPLY") == "true",
        "files": release_files(revision),
    }
    source = inspect.getsource(remote_worker_handoff) + "\n" + inspect.getsource(remote_rollout) + """
try:
    remote_rollout(remote_worker_handoff)
except Exception as error:
    print(error if type(error) is RuntimeError else type(error).__name__, flush=True)
    raise SystemExit(1) from None
"""
    with connect() as ssh:
        stdin, stdout, _ = ssh.exec_command("python3 -c " + shlex.quote(source), timeout=600)
        stdin.write(json.dumps(payload))
        stdin.flush()
        stdin.channel.shutdown_write()
        for line in stdout:
            print(line.rstrip(), flush=True)
        if stdout.channel.recv_exit_status():
            raise SystemExit(f"Studio Mail release failed on the pinned host {HOST}")


if __name__ == "__main__":
    main()
