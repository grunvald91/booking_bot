"""Run the existing Booking MCP app on the systemd-owned Unix socket.

Only the existing Booking API runtime configuration needed by the shared
booking/notification handlers is inherited. No credentials enter argv/logs.
"""
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

LIVE_KEYS = frozenset({
    "DATABASE_URL", "STUDIO_INTERNAL_KEY", "STUDIO_SSO_SECRET", "JWT_SECRET",
    "BOT_TOKEN", "BOT_USERNAME", "DB_TYPE", "DB_HOST", "DB_PORT", "DB_NAME",
    "DB_USER", "DB_PASSWORD", "TIMEZONE", "WEBAPP_URL", "ADMIN_IDS",
    "MLM_DB_HOST", "MLM_DB_PORT", "MLM_DB_NAME", "MLM_DB_USER",
    "MLM_DB_PASSWORD", "MLM_BOT_USERNAME",
})
REQUIRED = frozenset({"DATABASE_URL", "STUDIO_INTERNAL_KEY", "BOT_TOKEN"})
MCP_KEYS = ("BOOKING_MCP_SIGNING_KEY", "BOOKING_MCP_APPROVAL_KEY", "BOOKING_MCP_PREVIEW_KEY")


def select_live_env(raw: bytes) -> dict[str, str]:
    result = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep and key.decode("ascii", "ignore") in LIVE_KEYS:
            name = key.decode("ascii")
            if name in result:
                raise RuntimeError("Duplicate live runtime setting")
            result[name] = os.fsdecode(value)
    if not all(result.get(key) for key in REQUIRED):
        raise RuntimeError("Required Booking API runtime settings are missing")
    return result


def launch_env(raw: bytes, current: dict[str, str]) -> dict[str, str]:
    from cryptography.fernet import Fernet
    live = select_live_env(raw)
    keys = [current.get(k, "") for k in MCP_KEYS]
    if not all(re.fullmatch(r"[0-9a-f]{64}", k) for k in keys[:2]):
        raise RuntimeError("Invalid MCP signing/approval credentials")
    try:
        Fernet(keys[2].encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        raise RuntimeError("Invalid MCP preview credential") from None
    if len(set(keys)) != 3 or set(keys) & {live.get(k) for k in LIVE_KEYS}:
        raise RuntimeError("MCP credentials must be independent")
    return {**live, **dict(zip(MCP_KEYS, keys)), "PATH": current.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def main():
    if os.geteuid() != 0:
        raise RuntimeError("Expected verified root runtime identity")
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("Expected exactly one systemd socket")
    with socket.socket(fileno=os.dup(3)) as listener:
        if listener.family != socket.AF_UNIX or listener.getsockname() != "/run/servgo-booking-mcp/mcp.sock":
            raise RuntimeError("Unexpected socket")
        if not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
            raise RuntimeError("Socket is not listening")
    directory = Path("/run/servgo-booking-mcp").lstat()
    endpoint = Path("/run/servgo-booking-mcp/mcp.sock").lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o700
            or not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != 0 or stat.S_IMODE(endpoint.st_mode) != 0o600):
        raise RuntimeError("Unsafe private socket permissions")
    pid = subprocess.check_output(["systemctl", "show", "booking-web-api.service",
                                   "-p", "MainPID", "--value"], text=True).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError("Booking API not running")
    env = launch_env(Path(f"/proc/{pid}/environ").read_bytes(), dict(os.environ))
    os.set_inheritable(3, True)
    os.execve(sys.executable, [sys.executable, "-B", "-m", "uvicorn",
                             "web.api.booking_mcp:app", "--fd", "3", "--no-access-log"], env)


if __name__ == "__main__":
    main()
