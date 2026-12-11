"""Read-only live smoke for an already active private Booking MCP socket.

No deploy, restart, flag change, model request or booking mutation.
The explicit ServGo mode calls only the read-only booking_options tool. Connecting to a socket may start its existing socket-activated unit.
Only fixed diagnostic markers are printed; candidate IDs stay in the trusted SSH session.
"""
import os
from pathlib import Path
import re
import shlex
import stat

from scripts.deploy_business_creation_and_reminders import connect, run
from scripts.release_booking_mcp_stage import reviewed_bundle, verify_live
from scripts.resolve_booking_mcp_scope import resolve_servgo_scope

ROOT = "/opt/booking_bot"
GROWTH_CONTAINER = "ai-growth-os-api-1"
FILES = {
    "scripts/booking_mcp_service.py": ROOT + "/scripts/booking_mcp_service.py",
    "deploy/systemd/servgo-booking-mcp.socket": "/etc/systemd/system/servgo-booking-mcp.socket",
    "deploy/systemd/servgo-booking-mcp.service": "/etc/systemd/system/servgo-booking-mcp.service",
}
HOST_PROBE = """import os, stat, subprocess
from pathlib import Path

def probe():
    if os.geteuid() != 0:
        return 'not_root'
    for name in ('servgo-booking-mcp.socket', 'servgo-booking-mcp.service'):
        unit = subprocess.run(['systemctl', 'show', '--no-pager', '-p', 'FragmentPath',
                               '-p', 'DropInPaths', name], capture_output=True, text=True, timeout=10)
        fields = dict(line.split('=', 1) for line in unit.stdout.splitlines() if '=' in line)
        if unit.returncode or fields.get('FragmentPath') != '/etc/systemd/system/' + name or fields.get('DropInPaths') != '':
            return 'unit_definition_mismatch'
    state = subprocess.run(['systemctl', 'is-active', 'servgo-booking-mcp.socket'],
                           capture_output=True, text=True, timeout=10)
    if state.returncode or state.stdout.strip() != 'active':
        return 'socket_not_active'
    directory = Path('/run/servgo-booking-mcp').lstat()
    endpoint = Path('/run/servgo-booking-mcp/mcp.sock').lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or stat.S_IMODE(directory.st_mode) != 0o700:
        return 'unsafe_socket_directory'
    if not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != 0 or stat.S_IMODE(endpoint.st_mode) != 0o600:
        return 'unsafe_socket_file'
    version = subprocess.run(['/opt/booking_bot/.mcp-venv/bin/python', '-B', '-c',
                              "import importlib.metadata as m; print(m.version('mcp'))"],
                              capture_output=True, text=True, timeout=10)
    if version.returncode or version.stdout.strip() != '2.3.0':
        return 'sdk_version_mismatch'
    status = subprocess.run(['curl', '--silent', '--max-time', '10', '--unix-socket',
                             '/run/servgo-booking-mcp/mcp.sock', '-o', '/dev/null', '-w', '%{http_code}',
                             'http://127.0.0.1:8091/mcp'], capture_output=True, text=True, timeout=12)
    if status.returncode or status.stdout.strip() != '401':
        return 'host_auth_boundary_failed'
    return 'host_ok'

try:
    result = probe()
except Exception:
    result = 'host_probe_failed'
print('booking_mcp_smoke=' + result)
"""
GROWTH_PROBE = """import asyncio, importlib.metadata as md, os, stat, sys
from pathlib import Path

async def probe():
    from app.core.config import get_settings
    from app.dispatcher.booking_mcp_client import PRIVATE_URL, PRIVATE_SOCKET, _token, read_tool
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    import httpx2
    settings = get_settings()
    if md.version('mcp') != '2.3.0':
        return 'growth_sdk_version_mismatch'
    if settings.servgo_booking_mcp_url != PRIVATE_URL:
        return 'growth_url_mismatch'
    if not settings.servgo_booking_mcp_unix_socket_enabled:
        return 'growth_uds_disabled'
    if not stat.S_ISSOCK(Path(PRIVATE_SOCKET).lstat().st_mode):
        return 'growth_socket_missing'
    if not settings.servgo_booking_mcp_signing_key or not settings.servgo_booking_mcp_approval_key:
        return 'growth_keys_missing'
    transport = httpx2.AsyncHTTPTransport(uds=PRIVATE_SOCKET, trust_env=False)
    async with httpx2.AsyncClient(transport=transport, trust_env=False, timeout=10.0) as http:
        reply = await http.get(PRIVATE_URL)
        if reply.status_code != 401:
            return 'growth_auth_boundary_failed'
    # Initialize with a synthetic scope only: initialization validates bearer
    # authenticity, not live tenant access. Never list or call tools with it.
    user_id, business_id = map(int, sys.argv[1:3])
    token = _token(settings, user_id or 1, business_id or 1)
    transport = httpx2.AsyncHTTPTransport(uds=PRIVATE_SOCKET, trust_env=False)
    async with asyncio.timeout(25):
        async with httpx2.AsyncClient(transport=transport, trust_env=False, timeout=15.0,
                                      headers={'Authorization': 'Bearer ' + token}) as http:
            async with Client(streamable_http_client(PRIVATE_URL, http_client=http)) as client:
                if user_id and business_id:
                    tools = await client.list_tools()
                    names = {tool.name for tool in tools}
                    expected = {'booking_options', 'find_contacts', 'list_bookings',
                                'prepare_booking', 'prepare_reschedule', 'prepare_cancellation',
                                'prepare_service_change'}
                    if names != expected or len(tools) != len(expected):
                        return 'growth_catalog_mismatch'
                    # Call only the non-mutating options reader; never expose its data.
                    if len(sys.argv) > 3 and sys.argv[3] == 'servgo':
                        status, data = await read_tool(settings, user_id, business_id, 'booking_options', {})
                        if status != 200 or not isinstance(data, dict) or data.get('business_id') != business_id:
                            return 'growth_options_read_failed'
                        return 'growth_servgo_catalog_and_read_ok'
                    return 'growth_catalog_ok'
                return 'growth_initialize_ok'

try:
    result = asyncio.run(probe())
except FileNotFoundError:
    result = 'growth_socket_missing'
except Exception:
    result = 'growth_probe_failed'
print('booking_mcp_smoke=' + result)
"""
HOST_CODES = frozenset({"not_root", "unit_definition_mismatch", "socket_not_active",
    "unsafe_socket_directory", "unsafe_socket_file", "sdk_version_mismatch",
    "host_auth_boundary_failed", "host_probe_failed", "host_ok"})
GROWTH_CODES = frozenset({"growth_sdk_version_mismatch", "growth_url_mismatch",
    "growth_uds_disabled", "growth_socket_missing", "growth_keys_missing",
    "growth_auth_boundary_failed", "growth_catalog_mismatch", "growth_probe_failed",
    "growth_catalog_ok", "growth_initialize_ok", "growth_options_read_failed",
    "growth_servgo_catalog_and_read_ok"})
PREFIX = "booking_mcp_smoke="


def scope(env):
    raw = [env.get(k, "") for k in ("SMOKE_USER_ID", "SMOKE_BUSINESS_ID")]
    if raw == ["", ""]:
        return (0, 0)
    if not all(re.fullmatch(r"[1-9][0-9]{0,17}", value) for value in raw):
        raise RuntimeError("Provide both positive test actor and business IDs, or neither")
    return tuple(map(int, raw))


def check(client, command, codes, success, timeout):
    try:
        result = run(client, command, timeout=timeout)
    except Exception:
        raise RuntimeError("MCP smoke remote command failed") from None
    if not result.startswith(PREFIX) or result[len(PREFIX):] not in codes:
        raise RuntimeError("MCP smoke unexpected probe output")
    code = result[len(PREFIX):]
    print(PREFIX + code, flush=True)
    if code not in success:
        raise RuntimeError("MCP smoke blocked: " + code)


def smoke(client, sftp, desired, actor, verify_servgo=False):
    verify_live(sftp, desired)
    for name, target in FILES.items():
        info = sftp.lstat(target)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o644:
            raise RuntimeError("MCP smoke installed file metadata mismatch: " + name)
        with sftp.open(target, "rb") as stream:
            if stream.read() != desired[name]:
                raise RuntimeError("MCP smoke installed file differs: " + name)
    check(client, "python3 -B -c " + shlex.quote(HOST_PROBE), HOST_CODES, {"host_ok"}, 65)
    link_blocker = None
    if verify_servgo:
        if actor != (0, 0):
            raise RuntimeError('Choose ServGo auto-scope or explicit IDs, not both')
        uid, bid, link_blocker = resolve_servgo_scope(client, allow_transport_only=True)
        actor = (uid, bid)
    uid, bid = actor
    command = ("docker exec " + GROWTH_CONTAINER + " python -B -c " +
               shlex.quote(GROWTH_PROBE) + " " + str(uid) + " " + str(bid))
    expected = {"growth_catalog_ok"} if uid and bid else {"growth_initialize_ok"}
    if verify_servgo:
        command += " servgo"
        expected = {"growth_servgo_catalog_and_read_ok"}
    check(client, command, GROWTH_CODES, expected, 90 if verify_servgo else 60)
    if link_blocker:
        raise RuntimeError('Authorized MCP read succeeded; dispatcher link blocked: ' + link_blocker)


def main():
    actor = scope(os.environ)
    verify_servgo = os.environ.get("SMOKE_VERIFY_SERVGO", "false") == "true"
    if verify_servgo and actor != (0, 0):
        raise RuntimeError("Choose ServGo auto-scope or explicit IDs, not both")
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Missing existing GitHub SSH secret")
    desired = reviewed_bundle(Path(__file__).resolve().parents[1])
    with connect(password) as client, client.open_sftp() as sftp:
        smoke(client, sftp, desired, actor, verify_servgo=verify_servgo)


if __name__ == "__main__":
    main()
