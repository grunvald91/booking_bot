"""Resolve only the explicitly authorized ServGo test company.

No guessed actor IDs, tenant enumeration, credential logging or database writes.
The company must be uniquely named ServGo in Growth and already linked to an
active ServGo BookingBot business with its actual owner.
"""
import re
import shlex

from scripts.deploy_business_creation_and_reminders import run

GROWTH_SCOPE = """from sqlalchemy import text
from app.db.session import SessionLocal

def resolve():
    with SessionLocal() as db:
        rows = db.execute(text(
            "SELECT l.servgo_business_id FROM products p "
            "LEFT JOIN studio_business_links l ON l.product_id = p.id "
            "WHERE lower(trim(p.name)) = :name LIMIT 2"
        ), {"name": "servgo"}).all()
        if not rows:
            return 'company_missing'
        if len(rows) != 1:
            return 'company_ambiguous'
        business_id = rows[0][0]
        if type(business_id) is not int or business_id <= 0:
            return 'company_unlinked'
        return str(business_id)

try:
    result = resolve()
except Exception:
    result = 'growth_scope_query_failed'
print('booking_mcp_scope=' + result)
"""

BOOKING_QUERY = """import asyncio, sys
from sqlalchemy import text
from web.api.database import async_session, engine

async def resolve():
    try:
        async with async_session() as db:
            if engine.dialect.name == 'postgresql':
                await db.execute(text('SET TRANSACTION READ ONLY'))
            else:
                return 'booking_database_not_postgresql'
            rows = (await db.execute(text(
                "SELECT owner_id FROM businesses WHERE id = :id "
                "AND is_active = true AND lower(trim(name)) = :name LIMIT 2"
            ), {"id": int(sys.argv[1]), "name": "servgo"})).all()
            if len(rows) != 1:
                return 'booking_company_mismatch'
            owner_id = rows[0][0]
            if type(owner_id) is not int or owner_id <= 0:
                return 'booking_owner_missing'
            return str(owner_id)
    finally:
        await engine.dispose()

try:
    result = asyncio.run(resolve())
except Exception:
    result = 'booking_scope_query_failed'
print('booking_mcp_scope=' + result)
"""

HOST_SCOPE = """import os, subprocess, sys
from pathlib import Path

def resolve():
    pid = subprocess.check_output(
        ['systemctl', 'show', '-p', 'MainPID', '--value', 'booking-web-api.service'],
        text=True, timeout=10).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        return 'booking_api_not_running'
    prefix = b'DATABASE_URL='
    values = [item[len(prefix):] for item in Path('/proc/' + pid + '/environ').read_bytes().split(b'\\0')
              if item.startswith(prefix)]
    if len(values) != 1 or not values[0]:
        return 'booking_database_env_missing'
    python = '/opt/booking_bot/.mcp-venv/bin/python'
    os.chdir('/opt/booking_bot')
    os.execve(python, [python, '-B', '-c', sys.argv[1], sys.argv[2]],
              {'DATABASE_URL': os.fsdecode(values[0]), 'PATH': '/usr/bin:/bin',
               'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'})

try:
    result = resolve()
except Exception:
    result = 'booking_scope_query_failed'
print('booking_mcp_scope=' + result)
"""

PREFIX = "booking_mcp_scope="
GROWTH_ERRORS = frozenset({"company_missing", "company_ambiguous", "company_unlinked",
                           "growth_scope_query_failed"})
BOOKING_ERRORS = frozenset({"booking_api_not_running", "booking_database_env_missing",
                            "booking_database_not_postgresql", "booking_company_mismatch",
                            "booking_owner_missing", "booking_scope_query_failed"})


def scope_id(client, command, errors):
    try:
        output = run(client, command, timeout=45)
    except Exception:
        raise RuntimeError("ServGo scope command failed") from None
    if output.startswith(PREFIX):
        value = output[len(PREFIX):]
        if re.fullmatch(r"[1-9][0-9]{0,17}", value):
            return int(value)
        if value in errors:
            raise RuntimeError("ServGo scope blocked: " + value)
    raise RuntimeError("ServGo scope unexpected response")


def resolve_servgo_scope(client):
    business_id = scope_id(
        client, "docker exec ai-growth-os-api-1 python -B -c " + shlex.quote(GROWTH_SCOPE),
        GROWTH_ERRORS)
    owner_id = scope_id(
        client, "python3 -B -c " + shlex.quote(HOST_SCOPE) + " " +
        shlex.quote(BOOKING_QUERY) + " " + str(business_id), BOOKING_ERRORS)
    print("booking_mcp_scope=servgo_linked_owner_verified", flush=True)
    return owner_id, business_id
