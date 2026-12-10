"""Install the private service on the verified host; never activate it.

Run from the reviewed checkout on the host after the backend files are released.
Default is a read-only preflight. --apply is explicit and does not change any
existing Booking API/Growth service, config flags or database.
"""
import argparse
import ast
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

ROOT = Path("/opt/booking_bot")
VENV = ROOT / ".mcp-venv"
KEY_DIR = Path("/etc/servgo-booking-mcp")
HANDOFF = Path("/opt/ai_growth_os/deploy/booking_mcp.env")
UNITS = ("servgo-booking-mcp.socket", "servgo-booking-mcp.service")
SHARED = ("web/api/booking_mcp.py", "web/api/booking_mcp_preview.py", "web/api/booking_contract.py",
          "web/api/routes/studio_schedule.py", "web/api/routes/admin_voice.py",
          "web/api/routes/admin.py", "web/api/routes/studio_sso.py", "database/models.py",
          "requirements.txt", "web/api/requirements.txt", "web/api/requirements-booking-mcp.txt")



def unit_stage_state(unit):
    """Classify only explicitly reported systemd states, never raw output."""
    try:
        result = subprocess.run(
            ["systemctl", "show", "--no-pager", "--all",
             "--property=LoadState", "--property=ActiveState", unit],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "query_failed"
    fields = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in ("LoadState", "ActiveState") or key in fields:
            return "invalid_state"
        fields[key] = value
    if set(fields) != {"LoadState", "ActiveState"}:
        return "invalid_state"
    load, active = fields["LoadState"], fields["ActiveState"]
    if load == "not-found" and active == "inactive" and result.returncode in (0, 4):
        return "missing"
    if result.returncode != 0:
        return "query_failed"
    if active in ("active", "activating", "deactivating", "reloading", "failed", "maintenance", "refreshing"):
        return active
    if active != "inactive":
        return "invalid_state"
    if load == "loaded":
        return "inactive"
    if load in ("masked", "error", "bad-setting"):
        return "load_" + load.replace("-", "_")
    return "invalid_state"


def reviewed_source_equal(path: str, current: bytes | None, desired: bytes) -> bool:
    if current == desired:
        return True
    # Only the observed SSO formatting drift may be accepted, and only if
    # the complete ordered AST (including type comments) is identical.
    # Never replace the live file on this basis.
    if path != "web/api/routes/studio_sso.py" or current is None:
        return False
    try:
        a = ast.parse(current, filename=path, type_comments=True)
        b = ast.parse(desired, filename=path, type_comments=True)
        compile(current, path, "exec")
        compile(desired, path, "exec")
    except (SyntaxError, ValueError, TypeError):
        return False
    return ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)


def check_private(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Expected root-only regular credential file")


def install_new(path: Path, content: bytes, mode: int):
    if path.exists() or path.is_symlink():
        if path.is_symlink() or path.read_bytes() != content or stat.S_IMODE(path.stat().st_mode) != mode:
            raise RuntimeError("Existing staging file differs; refusing overwrite: " + path.name)
        return
    fd, temporary = tempfile.mkstemp(prefix=".booking-mcp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        # Exclusive publication: never replace an existing live file.
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def provision_preview(path: Path):
    import base64
    import secrets
    if path.exists() or path.is_symlink():
        check_private(path)
        key = path.read_bytes().strip().removeprefix(b"BOOKING_MCP_PREVIEW_KEY=")
        if not path.read_bytes().startswith(b"BOOKING_MCP_PREVIEW_KEY=") or len(key) != 44 or len(base64.b64decode(key, altchars=b"-_", validate=True)) != 32:
            raise RuntimeError("Invalid existing preview credential")
        return
    key = base64.urlsafe_b64encode(secrets.token_bytes(32))
    install_new(path, b"BOOKING_MCP_PREVIEW_KEY=" + key + b"\n", 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    checkout = Path(__file__).resolve().parents[1]
    if os.geteuid() != 0:
        raise RuntimeError("Run as root on the verified production host")
    for name in SHARED:
        if not (ROOT / name).is_file() or not reviewed_source_equal(name, (ROOT / name).read_bytes(), (checkout / name).read_bytes()):
            raise RuntimeError("Backend must first match the reviewed release: " + name)
    check_private(HANDOFF)
    for unit in UNITS:
        state = unit_stage_state(unit)
        if state not in ("inactive", "missing"):
            raise RuntimeError("MCP unit cannot be staged: " + unit + ": " + state)
    print("booking_mcp_stage_preflight=ok", flush=True)
    if not args.apply:
        return
    # Do not mutate the existing Booking API environment. Install a separate
    # venv and check it before publishing any unit.
    if not VENV.exists():
        try:
            subprocess.run([str(ROOT / "venv/bin/python"), "-m", "venv", str(VENV)], check=True)
            subprocess.run([str(VENV / "bin/python"), "-m", "pip", "install",
                            "-r", str(ROOT / "requirements.txt"), "-r", str(ROOT / "web/api/requirements.txt"),
                            "-r", str(ROOT / "web/api/requirements-booking-mcp.txt")], check=True)
        except Exception:
            shutil.rmtree(VENV, ignore_errors=True)
            raise
    subprocess.run([str(VENV / "bin/python"), "-m", "pip", "check"], check=True)
    subprocess.run([str(VENV / "bin/python"), "-c",
                    "import importlib.metadata as m; assert m.version('mcp') == '2.3.0'"], check=True)
    KEY_DIR.mkdir(mode=0o700, exist_ok=True)
    info = KEY_DIR.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
        raise RuntimeError("Unsafe preview credential directory")
    provision_preview(KEY_DIR / "preview.env")
    install_new(ROOT / "scripts/booking_mcp_service.py", (checkout / "scripts/booking_mcp_service.py").read_bytes(), 0o644)
    for unit in UNITS:
        install_new(Path("/etc/systemd/system") / unit, (checkout / "deploy/systemd" / unit).read_bytes(), 0o644)
    subprocess.run(["systemd-analyze", "verify", *[str(Path("/etc/systemd/system") / unit) for unit in UNITS]], check=True)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    print("booking_mcp_stage=installed_not_started", flush=True)


if __name__ == "__main__":
    main()
