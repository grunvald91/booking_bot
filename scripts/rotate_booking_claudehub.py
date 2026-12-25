"""One-time owner-authorized BookingBot credential synchronization. Never log credentials."""
from __future__ import annotations

import inspect
import os
import re
import shlex
import sys
from pathlib import Path

KEY = b"CLAUDEHUB_API_KEY"
TOKEN = re.compile(rb"[A-Za-z0-9._~+/-]{16,512}={0,2}")
LINE = re.compile(rb"(?m)^[ \t]*(?:export[ \t]+)?CLAUDEHUB_API_KEY[ \t]*=[^\r\n]*")

def replace_key(original, new):
    if not TOKEN.fullmatch(new):
        raise ValueError("Invalid new credential format")
    matches = list(LINE.finditer(original))
    if len(matches) != 1:
        raise ValueError("Expected exactly one existing credential declaration")
    match = matches[0]
    return original[:match.start()] + KEY + b"=" + new + original[match.end():]

def remote_rotate():
    import fcntl
    import hmac
    import os
    import signal
    import stat
    import subprocess
    import tempfile
    import time
    from pathlib import Path
    from dotenv import dotenv_values
    import io

    path = Path("/opt/booking_bot/.env")
    units = ("booking-web-api.service", "booking-bot.service")
    key = sys.stdin.buffer.read(1024)
    if not TOKEN.fullmatch(key):
        raise RuntimeError("credential_invalid")
    def command(*args, timeout=100):
        return subprocess.check_output(args, timeout=timeout, stderr=subprocess.DEVNULL).decode().strip()
    def env_value(data):
        result = dotenv_values(stream=io.StringIO(data.decode("utf-8")), interpolate=False)
        return (result.get(KEY.decode()) or "").encode()
    def proc_value(unit):
        pid = command("systemctl", "show", "-p", "MainPID", "--value", unit)
        if not pid.isdecimal() or int(pid) <= 1:
            raise RuntimeError("service_pid_missing")
        values = [v.split(b"=", 1)[1] for v in Path("/proc", pid, "environ").read_bytes().split(b"\0") if v.startswith(KEY + b"=")]
        if len(values) > 1:
            raise RuntimeError("ambiguous_process_environment")
        return values[0] if values else None
    def health():
        for unit in units:
            if command("systemctl", "is-active", unit) != "active":
                raise RuntimeError("service_inactive")
        for port, route in ((8000, "/health"), (8080, "/"), (8080, "/beauty")):
            for _ in range(20):
                try:
                    code = command("curl", "-sS", "--max-time", "3", "-o", "/dev/null", "-w", "%{http_code}",
                                   f"http://127.0.0.1:{port}{route}", timeout=5)
                except subprocess.SubprocessError:
                    code = "000"
                if code == "200":
                    break
                time.sleep(2)
            else:
                raise RuntimeError("http_health_failed")
    def atomic(data, original_info):
        fd, tmp_name = tempfile.mkstemp(prefix=".claudehub-rotate-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as fd_file:
                os.fchown(fd_file.fileno(), original_info.st_uid, original_info.st_gid)
                os.fchmod(fd_file.fileno(), stat.S_IMODE(original_info.st_mode))
                fd_file.write(data)
                fd_file.flush()
                os.fsync(fd_file.fileno())
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    def confirm(data, expected):
        if not hmac.compare_digest(env_value(data), expected):
            raise RuntimeError("dotenv_key_readback_mismatch")
        if path.read_bytes() != data:
            raise RuntimeError("dotenv_file_readback_mismatch")
    def stop_start(selected):
        if not selected:
            return
        command("systemctl", "stop", *selected, timeout=115)
        for unit in selected:
            if command("systemctl", "show", "-p", "ActiveState", "--value", unit) != "inactive":
                raise RuntimeError("graceful_stop_failed")
        command("systemctl", "start", *selected, timeout=90)
    def handler(signum, frame):
        raise RuntimeError("rotation_interrupted")
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, handler)
    with open("/run/lock/booking-claudehub-rotation.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original_info = path.lstat()
        if not stat.S_ISREG(original_info.st_mode) or original_info.st_nlink != 1:
            raise RuntimeError("unsafe_dotenv_location")
        original = path.read_bytes()
        prior = env_value(original)
        if not prior:
            raise RuntimeError("existing_key_missing")
        desired = replace_key(original, key)
        if not hmac.compare_digest(env_value(desired), key):
            raise RuntimeError("candidate_parse_failed")
        health()
        processes = {u: proc_value(u) for u in units}
        selected = []
        for unit in units:
            running = processes[unit]
            if running is not None and not (hmac.compare_digest(running, prior) or hmac.compare_digest(running, key)):
                raise RuntimeError("service_key_conflict")
            files = command("systemctl", "show", "-p", "EnvironmentFiles", "--value", unit)
            # Known shared production .env; only units that have it in their service
            # environment (or already expose the key) are restarted.
            if str(path) in files or running is not None:
                selected.append(unit)
            print(f"{unit}: startup_key_present={running is not None}; dotenv_unit_file={str(path) in files}", flush=True)
        if not selected:
            raise RuntimeError("key_consumer_not_established")
        if hmac.compare_digest(prior, key) and all(processes[u] is not None and hmac.compare_digest(processes[u], key) for u in selected):
            confirm(original, key)
            print("rotation=already_current; restart=no; runtime_key_match=yes; health=ok", flush=True)
            return
        if path.read_bytes() != original:
            raise RuntimeError("dotenv_changed_concurrently")
        touched = False
        try:
            if not hmac.compare_digest(prior, key):
                touched = True
                atomic(desired, original_info)
                confirm(desired, key)
            else:
                confirm(original, key)
            stop_start(selected)
            health()
            for unit in selected:
                current = proc_value(unit)
                if current is None or not hmac.compare_digest(current, key):
                    raise RuntimeError("runtime_key_readback_mismatch")
            confirm(desired if touched else original, key)
            print("rotation=complete; restart=yes; runtime_key_match=yes; health=ok; unchanged_other_settings=yes", flush=True)
        except BaseException:
            try:
                if touched:
                    # Do not silently overwrite an unrelated concurrent edit.
                    observed = path.read_bytes()
                    if observed not in (original, desired):
                        raise RuntimeError("rollback_concurrent_edit")
                    if observed == desired:
                        atomic(original, original_info)
                stop_start(selected)
                health()
                confirm(original, prior)
                print("rollback=verified; health=ok", flush=True)
            except BaseException:
                print("rollback=incomplete", flush=True)
            print("rotation_failure_stage=" + (str(sys.exc_info()[1]) if type(sys.exc_info()[1]) is RuntimeError and re.fullmatch(r"[a-z_]+", str(sys.exc_info()[1])) else "technical_error"), flush=True)
            raise RuntimeError("rotation_failed") from None

def main():
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Main branch required")
    from scripts.deploy_business_creation_and_reminders import connect
    secret = os.environ.get("ROTATION_KEY", "").encode()
    password = os.environ.get("SERVGO_PASSWORD", "")
    if not TOKEN.fullmatch(secret) or not password:
        raise RuntimeError("Required secret missing or malformed")
    source = "import sys, re\nKEY=" + repr(KEY) + "\nTOKEN=re.compile(" + repr(TOKEN.pattern) + ")\nLINE=re.compile(" + repr(LINE.pattern) + ")\n"
    source += inspect.getsource(replace_key) + "\n" + inspect.getsource(remote_rotate)
    source += "\ntry:\n    remote_rotate()\nexcept BaseException as e:\n    print('rotation_error=' + (str(e) if type(e) is RuntimeError and re.fullmatch(r'[a-z_]+', str(e)) else type(e).__name__), flush=True)\n    sys.exit(1)\n"
    with connect(password) as client:
        stdin, stdout, _ = client.exec_command("/opt/booking_bot/venv/bin/python -c " + shlex.quote(source), timeout=330)
        stdin.write(secret)
        stdin.flush()
        stdin.channel.shutdown_write()
        for line in stdout:
            # Only fixed markers from reviewed remote source are emitted.
            print(line.rstrip(), flush=True)
        if stdout.channel.recv_exit_status():
            raise RuntimeError("Production rotation failed; stderr suppressed")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("booking_rotation_failed=" + type(exc).__name__)
        sys.exit(1)
