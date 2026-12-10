"""One-time production staging of the reviewed private MCP service.

No Growth mode change, no booking writes and no existing service restart.
Credentials stay exclusively on the host. A failed smoke stops the new units.
"""
from pathlib import Path
import hashlib
import json
import os
import stat
import subprocess
import sys
import time

from stage_booking_mcp import ROOT, VENV, SHARED, HANDOFF, UNITS, reviewed_source_equal

GROWTH_RELEASE = "6a0a87a007d2a94d04f24ec4e31201b2bbe74301"
GROWTH_DEPLOY_BLOB = "6dadc80cba1c3c93c839ea85398b0a9db11f607a"
GROWTH = Path("/opt/ai_growth_os/deploy")
SOCKET = Path("/run/servgo-booking-mcp/mcp.sock")
CHECKOUT = Path(__file__).resolve().parents[1]
STAGE = "preflight"


def execute(*args, timeout=60):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=timeout).stdout.strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def root_file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0, "unsafe_file")
    return info


def preflight():
    require(os.geteuid() == 0, "not_root")
    script = GROWTH / "deploy_growth.py"
    root_file(script)
    content = script.read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
    require(blob == GROWTH_DEPLOY_BLOB, "growth_script_drift")
    settings = json.loads((GROWTH / "deploy.json").read_text())
    require(settings.get("booking_mcp_mode", "disabled") == "disabled", "growth_mode_not_disabled")
    code = "import os; assert os.getenv('RELEASE_SHA') == '" + GROWTH_RELEASE + "'; assert os.getenv('SERVGO_BOOKING_READ_TRANSPORT','rest') == 'rest'; assert not os.getenv('SERVGO_BOOKING_MCP_SIGNING_KEY'); print('ok')"
    require(execute("docker", "exec", "ai-growth-os-api-1", "python", "-c", code) == "ok", "growth_runtime_mismatch")
    for path in SHARED:
        root_file(ROOT / path)
        require(reviewed_source_equal(path, (ROOT / path).read_bytes(), (CHECKOUT / path).read_bytes()), "booking_backend_drift")
    info = root_file(GROWTH.parent / ".env")
    print("growth_env_mode=" + oct(stat.S_IMODE(info.st_mode)), flush=True)
    require(not info.st_mode & 0o077, "growth_env_not_private")
    for unit in UNITS:
        state = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True).stdout.strip()
        require(state in ("inactive", "unknown"), "mcp_already_active")
    require(execute("systemctl", "is-active", "booking-web-api.service") == "active", "booking_api_not_active")
    for port in (8000, 8091):
        require(execute("curl", "-fsS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5", f"http://127.0.0.1:{port}/health") == "200", "health_failed")
    print("booking_mcp_socket_preflight=ok", flush=True)


def apply():
    global STAGE
    preflight()
    STAGE = "key_provision"
    execute("python3", str(GROWTH / "deploy_growth.py"), "provision-booking-mcp")
    print("booking_mcp_keys=provisioned", flush=True)
    STAGE = "install"
    # The existing staging script checks the shared source again and creates
    # only a separate environment and previously absent service assets.
    scripts = ROOT / "scripts"
    scripts.mkdir(mode=0o755, exist_ok=True)
    info = scripts.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, "unsafe_scripts_directory")
    execute("python3", str(CHECKOUT / "scripts/stage_booking_mcp.py"), "--apply", timeout=900)
    print("booking_mcp_service=installed", flush=True)
    STAGE = "socket_smoke"
    try:
        execute("systemctl", "start", "servgo-booking-mcp.socket")
        execute(str(VENV / "bin/python"), str(CHECKOUT / "scripts/smoke_booking_mcp_socket.py"), timeout=60)
        require(execute("systemctl", "is-active", "servgo-booking-mcp.service") == "active", "mcp_service_not_active")
        for port in (8000, 8091):
            require(execute("curl", "-fsS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5", f"http://127.0.0.1:{port}/health") == "200", "health_failed")
        execute("systemctl", "enable", "servgo-booking-mcp.socket")
    except Exception:
        subprocess.run(["systemctl", "disable", "--now", "servgo-booking-mcp.socket"], capture_output=True)
        subprocess.run(["systemctl", "stop", "servgo-booking-mcp.service"], capture_output=True)
        print("booking_mcp_socket_rollback=stopped", flush=True)
        raise
    print("booking_mcp_socket_stage=ready;growth_mode=disabled;no_booking_writes=true", flush=True)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--apply"]:
            apply()
        elif not sys.argv[1:]:
            preflight()
        else:
            raise RuntimeError("invalid_arguments")
    except Exception as exc:
        # Never output exception details from pip, subprocesses or credentials.
        reason = str(exc) if type(exc) is RuntimeError and str(exc).replace("_", "").isalnum() and len(str(exc)) < 80 else type(exc).__name__
        print("booking_mcp_stage_failure=" + STAGE + ":" + reason, flush=True)
        sys.exit(1)
