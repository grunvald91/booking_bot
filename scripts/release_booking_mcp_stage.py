"""Guarded GitHub Actions entry point for the reviewed, inactive MCP staging script.

Default mode reads production only. Apply uploads an allowlisted temporary
review bundle, runs the existing staging script, and removes the bundle.
No service start, feature flag change, model request or booking write.
"""
import inspect
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat

from scripts.deploy_business_creation_and_reminders import connect, run
from scripts.stage_booking_mcp import SHARED, reviewed_source_equal, unit_stage_state

ROOT = "/opt/booking_bot"
BUNDLE = (*SHARED, "scripts/stage_booking_mcp.py",
          "scripts/booking_mcp_service.py",
          "deploy/systemd/servgo-booking-mcp.socket",
          "deploy/systemd/servgo-booking-mcp.service")
PREFIX = "/tmp/servgo-booking-mcp-stage."
TEMP_RE = re.compile(r"/tmp/servgo-booking-mcp-stage\.[a-zA-Z0-9]{10}")
PREFLIGHT = inspect.getsource(unit_stage_state) + """\nimport os, stat, subprocess
from pathlib import Path

def probe(allow_missing=True):
    if os.geteuid() != 0:
        return 'not_root'
    p = Path('/opt/ai_growth_os/deploy/booking_mcp.env')
    try:
        i = p.lstat()
    except FileNotFoundError:
        return 'handoff_missing'
    except OSError:
        return 'handoff_stat_failed'
    if not stat.S_ISREG(i.st_mode):
        return 'handoff_not_regular'
    if i.st_uid != 0:
        return 'handoff_not_root_owned'
    if stat.S_IMODE(i.st_mode) != 0o600:
        return 'handoff_mode_not_0600'
    for label, unit in (('socket', 'servgo-booking-mcp.socket'),
                        ('service', 'servgo-booking-mcp.service')):
        state = unit_stage_state(unit)
        if state != 'inactive' and not (allow_missing and state == 'missing'):
            return label + '_' + state
    return 'ok'

print('booking_mcp_stage_host_preflight=' + probe())
"""
PREFLIGHT_CODES = frozenset({
    "not_root", "handoff_missing", "handoff_stat_failed",
    "handoff_not_regular", "handoff_not_root_owned", "handoff_mode_not_0600",
    *(label + "_" + state for label in ("socket", "service")
      for state in ("query_failed", "invalid_state", "missing", "active", "activating",
                    "deactivating", "reloading", "failed", "maintenance", "refreshing",
                    "load_masked", "load_error", "load_bad_setting")),
})
PREFLIGHT_PREFIX = "booking_mcp_stage_host_preflight="


def verify_host(client, phase):
    # The remote probe emits only fixed codes. Never echo arbitrary stdout/stderr.
    try:
        source = PREFLIGHT if phase == "before-stage" else PREFLIGHT.replace("probe())", "probe(False))")
        response = run(client, "python3 -B -c " + shlex.quote(source))
    except Exception:
        raise RuntimeError("MCP " + phase + " preflight: remote_probe_failed") from None
    if response == PREFLIGHT_PREFIX + "ok":
        return
    if response.startswith(PREFLIGHT_PREFIX):
        code = response[len(PREFLIGHT_PREFIX):]
        if code in PREFLIGHT_CODES:
            raise RuntimeError("MCP " + phase + " preflight: " + code)
    raise RuntimeError("MCP " + phase + " preflight: invalid_probe_response")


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
    verify_host(client, "before-stage")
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
        verify_host(client, "after-stage")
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
