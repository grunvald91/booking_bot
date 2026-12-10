"""Guarded GitHub Actions entry point for the reviewed, inactive MCP staging script.

Default mode reads production only. Apply uploads an allowlisted temporary
review bundle, runs the existing staging script, and removes the bundle.
No service start, feature flag change, model request or booking write.
"""
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat

from scripts.deploy_business_creation_and_reminders import connect, run
from scripts.stage_booking_mcp import SHARED, reviewed_source_equal

ROOT = "/opt/booking_bot"
BUNDLE = (*SHARED, "scripts/stage_booking_mcp.py",
          "scripts/booking_mcp_service.py",
          "deploy/systemd/servgo-booking-mcp.socket",
          "deploy/systemd/servgo-booking-mcp.service")
PREFIX = "/tmp/servgo-booking-mcp-stage."
TEMP_RE = re.compile(r"/tmp/servgo-booking-mcp-stage\.[a-zA-Z0-9]{10}")
PREFLIGHT = """import os, stat, subprocess
from pathlib import Path
assert os.geteuid() == 0
p = Path('/opt/ai_growth_os/deploy/booking_mcp.env')
i = p.lstat()
if not stat.S_ISREG(i.st_mode) or i.st_uid != 0 or stat.S_IMODE(i.st_mode) != 0o600:
    raise RuntimeError('Expected root-only handoff')
for unit in ('servgo-booking-mcp.socket', 'servgo-booking-mcp.service'):
    state = subprocess.run(['systemctl', 'is-active', unit], capture_output=True, text=True)
    if state.stdout.strip() not in ('inactive', 'unknown'):
        raise RuntimeError('MCP unit is not inactive')
print('booking_mcp_stage_host_preflight=ok')
"""


def apply_requested(env):
    value = env.get("APPLY", "false")
    if value not in ("true", "false"):
        raise RuntimeError("Invalid APPLY")
    if value == "true" and (env.get("GITHUB_REF") != "refs/heads/main"
                            or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
                            or not env.get("GITHUB_ACTOR")
                            or env.get("GITHUB_ACTOR") != env.get("GITHUB_REPOSITORY_OWNER")):
        raise RuntimeError("Apply requires owner-dispatched reviewed main")
    return value == "true"


def reviewed_bundle(checkout):
    result = {}
    for path in BUNDLE:
        source = checkout / path
        if source.is_symlink() or not source.is_file():
            raise RuntimeError("Missing or unsafe review file: " + path)
        result[path] = source.read_bytes()
    return result


def verify_live(sftp, desired):
    for path in SHARED:
        target = ROOT + "/" + path
        info = sftp.lstat(target)
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Unsafe production source: " + path)
        with sftp.open(target, "rb") as stream:
            current = stream.read()
        if not reviewed_source_equal(path, current, desired[path]):
            raise RuntimeError("Backend drift: " + path)


def stage(client, sftp, desired, apply):
    verify_live(sftp, desired)
    if run(client, "python3 -B -c " + shlex.quote(PREFLIGHT)) != "booking_mcp_stage_host_preflight=ok":
        raise RuntimeError("Unexpected staging preflight response")
    print("booking_mcp_stage_preflight=ok", flush=True)
    if not apply:
        return
    temp = run(client, "umask 077; mktemp -d " + PREFIX + "XXXXXXXXXX")
    if TEMP_RE.fullmatch(temp) is None:
        raise RuntimeError("Unexpected staging directory; refusing upload")
    try:
        # Only the reviewed allowlist is copied into a fresh root-only directory.
        dirs = sorted({str(PurePosixPath(p).parent) for p in BUNDLE}, key=lambda p: (p.count("/"), p))
        for parent in dirs:
            if parent != ".":
                run(client, "install -d -m 0700 -- " + shlex.quote(temp + "/" + parent))
        for path in BUNDLE:
            target = temp + "/" + path
            with sftp.open(target, "wx") as stream:
                stream.write(desired[path])
            sftp.chmod(target, 0o600)
            with sftp.open(target, "rb") as stream:
                if stream.read() != desired[path]:
                    raise RuntimeError("Review bundle upload verification failed: " + path)
        output = run(client, "python3 -B " + shlex.quote(temp + "/scripts/stage_booking_mcp.py") + " --apply", timeout=600)
        # Pip and systemd may emit operational details. Never relay raw output.
        if "booking_mcp_stage=installed_not_started" not in output.splitlines():
            raise RuntimeError("Staging completion marker absent")
        if run(client, "python3 -B -c " + shlex.quote(PREFLIGHT)) != "booking_mcp_stage_host_preflight=ok":
            raise RuntimeError("Post-stage inactive-service check failed")
    finally:
        run(client, "rm -rf -- " + shlex.quote(temp))
    print("booking_mcp_stage=installed_not_started flags_unchanged=yes", flush=True)


def main():
    apply = apply_requested(os.environ)
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Missing existing GitHub SSH secret")
    desired = reviewed_bundle(Path(__file__).resolve().parents[1])
    with connect(password) as client, client.open_sftp() as sftp:
        stage(client, sftp, desired, apply)


if __name__ == "__main__":
    main()
