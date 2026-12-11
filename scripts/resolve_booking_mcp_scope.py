"""Resolve a uniquely linked company of the configured production smoke owner.

Reuses the trusted actor selection of admin_voice_live_smoke.py (#212).
No guessed actor IDs, cross-owner enumeration, company linking or writes.
Only bounded candidate IDs travel over the existing authenticated SSH session;
no IDs, credentials or customer data are printed into the CI log.
"""
import re
import shlex

from scripts.deploy_business_creation_and_reminders import run

HOST_SCOPE = """import json, re, subprocess, urllib.error, urllib.parse, urllib.request
from pathlib import Path

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def resolve():
    pid = subprocess.check_output(
        ['systemctl', 'show', '-p', 'MainPID', '--value', 'booking-web-api.service'],
        text=True, timeout=10).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        return 'booking_api_not_running'
    allowed = {b'STUDIO_INTERNAL_KEY', b'SERVGO_VOICE_SMOKE_USER_ID',
               b'SERVGO_MAIL_OWNER_USER_ID', b'SERVGO_VOICE_SMOKE_BUSINESS_ID'}
    env = {}
    for entry in Path('/proc/' + pid + '/environ').read_bytes().split(b'\\0'):
        name, sep, value = entry.partition(b'=')
        if sep and name in allowed:
            if name in env:
                return 'booking_scope_env_duplicate'
            env[name] = value
    key = env.get(b'STUDIO_INTERNAL_KEY', b'').decode('ascii')
    actor = env.get(b'SERVGO_VOICE_SMOKE_USER_ID') or env.get(b'SERVGO_MAIL_OWNER_USER_ID', b'')
    explicit = env.get(b'SERVGO_VOICE_SMOKE_BUSINESS_ID', b'')
    if len(key) < 32 or not re.fullmatch(rb'[1-9][0-9]{0,17}', actor):
        return 'configured_smoke_owner_missing'
    if explicit and not re.fullmatch(rb'[1-9][0-9]{0,17}', explicit):
        return 'configured_smoke_business_invalid'
    query = urllib.parse.urlencode({'user_id': int(actor)})
    request = urllib.request.Request(
        'http://127.0.0.1:8000/internal/studio/businesses?' + query,
        headers={'X-Studio-Key': key, 'Accept': 'application/json', 'Cache-Control': 'no-store'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=15) as response:
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                return 'owner_scope_unavailable'
            raw = response.read(1000001)
    except urllib.error.HTTPError:
        return 'owner_scope_unavailable'
    if len(raw) > 1000000:
        return 'owner_scope_invalid'
    rows = json.loads(raw)
    if not isinstance(rows, list):
        return 'owner_scope_invalid'
    ids = sorted({row['id'] for row in rows if isinstance(row, dict)
                  and type(row.get('id')) is int and 0 < row['id'] < 10**18
                  and row.get('role') in ('owner', 'co_owner')})
    if explicit:
        if int(explicit) not in ids:
            return 'configured_smoke_business_not_owned'
        ids = [int(explicit)]
    if not ids:
        return 'owner_companies_missing'
    if len(ids) > 100:
        return 'owner_scope_requires_explicit_business'
    return str(int(actor)) + ':' + ','.join(map(str, ids))

try:
    result = resolve()
except Exception:
    result = 'booking_scope_query_failed'
print('booking_mcp_scope=' + result)
"""

GROWTH_SCOPE = """import re, sys
from sqlalchemy import text
from app.db.session import SessionLocal

def resolve():
    if not 1 <= len(sys.argv[1:]) <= 100 or not all(
            re.fullmatch(r'[1-9][0-9]{0,17}', value) for value in sys.argv[1:]):
        return 'growth_scope_invalid_candidates'
    candidates = list(map(int, sys.argv[1:]))
    with SessionLocal() as db:
        # Distinguish no link, dangling link, and ambiguous product mapping.
        # All queries are restricted to the configured owner's candidates.
        linked = 0
        dangling = 0
        ambiguous = 0
        for business_id in candidates:
            rows = db.execute(text(
                'SELECT p.id, (SELECT COUNT(*) FROM studio_business_links other '
                'WHERE other.product_id = l.product_id) '
                'FROM studio_business_links l LEFT JOIN products p ON p.id = l.product_id '
                'WHERE l.servgo_business_id = :business_id LIMIT 2'
            ), {'business_id': business_id}).all()
            if not rows:
                continue
            linked += 1
            if len(rows) != 1 or rows[0][1] != 1:
                ambiguous += 1
                continue
            if rows[0][0] is None:
                dangling += 1
                continue
            return str(business_id)
    if not linked:
        return 'owner_links_absent'
    if ambiguous and dangling:
        return 'owner_links_mixed_invalid'
    if ambiguous:
        return 'owner_links_ambiguous'
    return 'owner_links_dangling'

try:
    result = resolve()
except Exception:
    result = 'growth_scope_query_failed'
print('booking_mcp_scope=' + result)
"""

PREFIX = "booking_mcp_scope="
BOOKING_ERRORS = frozenset({
    "booking_api_not_running", "booking_scope_env_duplicate",
    "configured_smoke_owner_missing", "configured_smoke_business_invalid",
    "owner_scope_unavailable", "owner_scope_invalid",
    "configured_smoke_business_not_owned", "owner_companies_missing",
    "booking_scope_query_failed", "owner_scope_requires_explicit_business",
})
GROWTH_ERRORS = frozenset({
    "growth_scope_invalid_candidates",
    "growth_scope_query_failed",
})
ID_PATTERN = r"[1-9][0-9]{0,17}"
LINK_BLOCKERS = frozenset({"owner_links_absent", "owner_links_ambiguous",
                          "owner_links_dangling", "owner_links_mixed_invalid"})


def scope_value(client, command, errors):
    try:
        output = run(client, command, timeout=45)
    except Exception:
        raise RuntimeError("MCP scope command failed") from None
    if not output.startswith(PREFIX):
        raise RuntimeError("MCP scope unexpected response")
    value = output[len(PREFIX):]
    if value in errors:
        raise RuntimeError("MCP scope blocked: " + value)
    return value


def parse_owner_candidates(value):
    if not re.fullmatch(ID_PATTERN + ":" + ID_PATTERN +
                        "(?:," + ID_PATTERN + "){0,99}", value):
        raise RuntimeError("MCP scope unexpected owner response")
    actor, raw_ids = value.split(":")
    candidates = tuple(map(int, raw_ids.split(",")))
    if len(set(candidates)) != len(candidates):
        raise RuntimeError("MCP scope duplicate owner candidates")
    return int(actor), candidates


def resolve_servgo_scope(client, *, allow_transport_only=False):
    raw = scope_value(client, "python3 -B -c " + shlex.quote(HOST_SCOPE), BOOKING_ERRORS)
    actor, candidates = parse_owner_candidates(raw)
    selected = scope_value(
        client, "docker exec ai-growth-os-api-1 python -B -c " + shlex.quote(GROWTH_SCOPE) +
        " " + " ".join(map(str, candidates)), GROWTH_ERRORS)
    if selected in LINK_BLOCKERS:
        print(PREFIX + selected, flush=True)
        if allow_transport_only:
            # This owner already has verified BookingBot access; MCP itself
            # does not require a Growth product. Never treat this as cutover-ready.
            return actor, candidates[0], selected
        raise RuntimeError("MCP scope blocked: " + selected)
    if not re.fullmatch(ID_PATTERN, selected) or int(selected) not in candidates:
        raise RuntimeError("MCP scope unexpected linked company")
    print("booking_mcp_scope=configured_owner_unique_link_verified", flush=True)
    if allow_transport_only:
        return actor, int(selected), None
    return actor, int(selected)
