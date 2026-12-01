"""Additive push binding migration. Execute in the live API environment only.

No notification delivery, subscription updates, service restart or credentials
in stdout. The previous application ignores the added column.
"""
import asyncio
import os
import pathlib
import subprocess
import sys
import time

from sqlalchemy import text
from sqlalchemy.engine import make_url

TABLE = "public.push_subscriptions"
ALTER = "ALTER TABLE public.push_subscriptions ADD COLUMN binding_scope VARCHAR(64) NOT NULL DEFAULT 'legacy'"
COLUMN_SQL = """SELECT data_type, character_maximum_length, is_nullable, column_default
FROM information_schema.columns WHERE table_schema='public'
AND table_name='push_subscriptions' AND column_name='binding_scope'"""
CHECK_TABLE_SQL = """SELECT to_regclass('public.push_subscriptions') IS NOT NULL
AND to_regclass('push_subscriptions') = to_regclass('public.push_subscriptions')"""
CHECK_FIELDS_SQL = """SELECT count(*) FROM information_schema.columns
WHERE table_schema='public' AND table_name='push_subscriptions'
AND column_name IN ('id','user_id','endpoint','p256dh','auth','is_active')"""


def schema_state(row):
    if row is None:
        return "missing"
    if tuple(row) == ("character varying", 64, "NO", "'legacy'::character varying"):
        return "ready"
    raise RuntimeError("Unexpected existing push binding column; no changes")


async def state(conn):
    if not (await conn.execute(text(CHECK_TABLE_SQL))).scalar() or (await conn.execute(text(CHECK_FIELDS_SQL))).scalar() != 6:
        raise RuntimeError("Unexpected database or push table")
    return schema_state((await conn.execute(text(COLUMN_SQL))).first())


def backup_schema(url, directory):
    # The change is additive and transactional; back up only the old table DDL.
    # No subscription keys or customer records are copied to a new file.
    address = make_url(url)
    if address.get_backend_name() != "postgresql" or not address.database or address.query:
        raise RuntimeError("Unexpected database connection configuration")
    env = os.environ.copy()
    for key in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE", "PGSERVICE", "PGSERVICEFILE"):
        env.pop(key, None)
    for key, value in (("PGHOST", address.host), ("PGPORT", address.port),
                       ("PGUSER", address.username), ("PGPASSWORD", address.password)):
        if value is not None:
            env[key] = str(value)
    directory = pathlib.Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise RuntimeError("Unsafe backup directory")
    path = directory / ("push-schema-" + str(time.time_ns()) + ".sql")
    with path.open("xb") as out:
        os.chmod(path, 0o600)
        subprocess.run(["pg_dump", "--schema-only", "--no-owner", "--no-privileges",
                        "--table=" + TABLE, "--dbname=" + address.database],
                       env=env, stdin=subprocess.DEVNULL, stdout=out,
                       stderr=subprocess.DEVNULL, check=True, timeout=30)
    if path.stat().st_size < 128 or "CREATE TABLE public.push_subscriptions" not in path.read_text():
        raise RuntimeError("Schema backup not verified")
    print("PUSH_SCHEMA_BACKUP=verified", flush=True)


async def migrate(engine, database_url, mode):
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Expected production PostgreSQL")
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL statement_timeout = '15s'"))
        await conn.execute(text("SET LOCAL lock_timeout = '3s'"))
        if mode != "apply":
            await conn.execute(text("SET TRANSACTION READ ONLY"))
        before = await state(conn)
        if mode == "verify" and before != "ready":
            raise RuntimeError("Push schema must be migrated first")
        if mode != "apply" or before == "ready":
            print("PUSH_SCOPE_SCHEMA=" + before.upper(), flush=True)
            return
        # Serialize this migration with itself, without waiting for a long lock.
        if not (await conn.execute(text("SELECT pg_try_advisory_xact_lock(783221, 1)"))).scalar():
            raise RuntimeError("Push migration already running")
        if await state(conn) == "ready":
            print("PUSH_SCOPE_SCHEMA=READY", flush=True)
            return
        backup_schema(database_url, "/opt/booking_bot/.servgo-push-schema-backups")
        await conn.execute(text(ALTER))
        if await state(conn) != "ready":
            raise RuntimeError("Push column did not validate")
    # Commit completed. Independently re-read in a new transaction.
    async with engine.begin() as conn:
        await conn.execute(text("SET TRANSACTION READ ONLY"))
        if await state(conn) != "ready":
            raise RuntimeError("Committed push schema not verified")
    print("PUSH_SCOPE_SCHEMA=APPLIED_VERIFIED", flush=True)


async def main():
    # The operator imports this file in the exact existing live API environment.
    from web.api.database import engine, DATABASE_URL
    try:
        await migrate(engine, DATABASE_URL, sys.argv[1])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"preflight", "apply", "verify"}:
        raise SystemExit("Expected preflight, apply or verify")
    asyncio.run(main())
