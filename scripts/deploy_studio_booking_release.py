"""Release only reviewed Studio booking changes; default is strictly read-only."""
import ast
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

import paramiko
from scripts.deploy_studio_backend import (
    HOST,ROOT,SERVICE,PinnedKey,run,read,put,code_of,wait_health,handoff_ready,sql_statements,
)

BASE="b2583c49993846c3e605bb72fe95aed14054724b"
TARGET="4f7a4aebd8c3eed36f3398228e6ec068339a9347"
FILES=("database/models.py","web/api/routes/admin.py","web/api/routes/crm.py","web/api/routes/studio_schedule.py")
MIGRATION="migrations/add_studio_booking_requests.sql"
BACKUP_ROOT="/root/servgo-studio-booking-releases"


def git_file(ref,path):
    return subprocess.check_output(["git","show",ref+":"+path])


def merge_file(live,base,target,path):
    """Three-way merge only the reviewed delta; never resolve overlapping edits automatically."""
    if live==target:
        return live
    if live==base:
        return target
    with tempfile.TemporaryDirectory() as directory:
        files=[Path(directory)/s for s in ("live","base","target")]
        for p,data in zip(files,(live,base,target)):
            p.write_bytes(data)
        result=subprocess.run(["git","merge-file","-p",*map(str,files)],capture_output=True)
        if result.returncode:
            raise RuntimeError("Conflicting live changes: "+path)
        return result.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def functions(source):
    tree=ast.parse(source)
    return {n.name:ast.dump(n,include_attributes=False) for n in tree.body
            if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))}


def verify_dependencies(sftp,plan):
    # The change relies on the existing shared booking safety, pricing,
    # slot and notification implementations. Refuse an unknown live revision
    # rather than silently replacing a diverged dependency.
    checks={
        "database/booking_safety.py":("lock_resource_days","ensure_resource_available",
            "contiguous_visit_bookings","booking_resource_duration","service_occupies_resource"),
        "database/booking_changes.py":("change_booking_service",),
        "web/api/routes/client.py":("get_slots","_incompatible_resource_services"),
        "web/api/routes/studio_sso.py":("studio_role","_secret"),
        "bot/services/notification_events.py":("dispatch_booking_event","clear_upcoming_reminder_deliveries"),
    }
    for path,names in checks.items():
        live=read(sftp,ROOT+"/"+path)
        if live is None:
            raise RuntimeError("Missing dependency: "+path)
        a,b=functions(live),functions(git_file(TARGET,path))
        for name in names:
            if name not in b or a.get(name)!=b[name]:
                raise RuntimeError("Dependency drift: "+path+":"+name)
        print("dependency_ok="+path)
    for path,names in {
        "database/models.py":("StudioBookingRequest",),
        "web/api/routes/admin.py":("insert_manual_visit","notify_manual_visit","move_admin_visit",
            "notify_admin_reschedule","apply_admin_visit_status","notify_admin_status"),
        "web/api/routes/crm.py":("insert_contact","_find","_row","_list_contacts"),
        "web/api/routes/studio_schedule.py":("studio_booking_confirm","studio_move_confirm",
            "studio_cancel_confirm","studio_service_confirm"),
    }.items():
        a=functions(plan[path]);b=functions(git_file(TARGET,path))
        if any(a.get(n)!=b.get(n) or n not in a for n in names):
            raise RuntimeError("Merged feature differs from reviewed implementation: "+path)


DB_CODE=r"""
import asyncio, json, os, pathlib, subprocess, sys
from sqlalchemy import text
from database.database import engine

COLUMNS={"request_id","business_id","actor_id","fingerprint","booking_id","created_at","operation"}
async def schema(conn):
    rows=await conn.execute(text("SELECT column_name FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name='studio_booking_requests'"))
    return {row[0] for row in rows}

async def main():
    mode=sys.argv[1]
    async with engine.connect() as conn:
        if conn.dialect.name!="postgresql":
            raise RuntimeError("PostgreSQL required")
        columns=await schema(conn)
        await conn.rollback()
    if columns and not (COLUMNS-{"operation"})<=columns:
        raise RuntimeError("Existing receipt schema unexpected")
    if mode=="check":
        subprocess.run(["pg_dump","--version"],check=True,stdout=subprocess.DEVNULL)
        print("postgresql=yes; pg_dump=yes; receipt_columns="+",".join(sorted(columns)))
    elif mode=="backup":
        directory=pathlib.Path(sys.argv[2])
        url=engine.url
        env=dict(os.environ,PGHOST=url.host or "",PGPORT=str(url.port or 5432),
            PGUSER=url.username or "",PGPASSWORD=url.password or "",PGDATABASE=url.database or "")
        # A schema dump and, if present, the only table touched by the migration.
        for name,extra in [("schema.dump",["--schema-only"])] + (
            [("receipts.dump",["--table=studio_booking_requests"])] if columns else []):
            dest=directory/name
            subprocess.run(["pg_dump","--no-password","--format=custom","--file="+str(dest),*extra],
                env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=90)
            dest.chmod(0o600)
            if not dest.stat().st_size: raise RuntimeError("Empty backup")
        print("database_backup=ok")
    elif mode=="migrate":
        sql=sys.stdin.read()
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            await conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            for statement in [s.strip() for s in sql.split(";") if s.strip()]:
                await conn.execute(text(statement))
            if not COLUMNS<=await schema(conn):
                raise RuntimeError("Receipt migration incomplete")
            # Verify PK/FKs, operation default and NOT NULL, rather than only table existence.
            rows=await conn.execute(text("SELECT constraint_type FROM information_schema.table_constraints "
                "WHERE table_schema=current_schema() AND table_name='studio_booking_requests'"))
            kinds=[row[0] for row in rows]
            if "PRIMARY KEY" not in kinds or kinds.count("FOREIGN KEY")<2:
                raise RuntimeError("Receipt constraints missing")
            row=(await conn.execute(text("SELECT is_nullable,column_default FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name='studio_booking_requests' AND column_name='operation'"))).one()
            if row[0]!="NO" or "create" not in (row[1] or ""):
                raise RuntimeError("Receipt operation schema invalid")
        print("receipt_migration=ok")
    await engine.dispose()
asyncio.run(main())
"""


def db_command(client,mode,directory="",sql=""):
    cmd="cd "+ROOT+" && ./venv/bin/python -c "+shlex.quote(DB_CODE)+" "+shlex.quote(mode)
    if directory:
        cmd+=" "+shlex.quote(directory)
    if sql:
        cmd+=" <<'SQL'\n"+sql+"\nSQL"
    return run(client,cmd,timeout=180)


def probe(client):
    # Validate actual registered paths without sending valid credentials
    # or mutating a booking. POST bodies use invalid tenant IDs.
    for path in ("booking-options","booking-contacts","booking-move-list","booking-result",
                 "booking-move-result","booking-cancel-result","booking-service-result"):
        query="?business_id=0&user_id=0"
        if path.endswith("-result") or path=="booking-result":
            query+="&request_id="+"a"*32
        code=code_of(client,"/internal/studio/"+path+query)
        if code!="403":
            raise RuntimeError("Unexpected unauthorized status: "+path+"="+code)
    selection={"booking_id":1,"service_id":1,"resource_id":1,"day":"2027-01-01","time":"10:00",
               "contact_key":"u:1"}
    routes={"booking-preview":("contact_key","service_id","resource_id","day","time"),
        "booking-move-preview":("booking_id","resource_id","day","time"),
        "booking-cancel-preview":("booking_id",),"booking-service-preview":("booking_id","service_id")}
    for path,keys in routes.items():
        for confirm in (False,True):
            endpoint=path.replace("-preview","-confirm") if confirm else path
            data={k:selection[k] for k in keys}
            if confirm: data.update(request_id="a"*32,fingerprint="b"*64,expires_at=1)
            cmd="curl -sS --max-time 8 -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d "+shlex.quote(json.dumps(data))+" "+shlex.quote("http://127.0.0.1:8000/internal/studio/"+endpoint+"?business_id=0&user_id=0")
            if run(client,cmd)!="403":
                raise RuntimeError("Unauthorized probe failed: "+endpoint)
    print("booking_routes_unauthorized=ok")


def main():
    password=os.environ.get("SERVGO_PASSWORD")
    if not password: raise RuntimeError("Missing SSH secret")
    expected=os.environ.get("EXPECTED_PLAN","").strip()
    apply=os.environ.get("APPLY","false").lower()=="true"
    client=paramiko.SSHClient()
    client.set_missing_host_key_policy(PinnedKey())
    client.connect(HOST,username="root",password=password,allow_agent=False,look_for_keys=False,
                   timeout=15,banner_timeout=25,auth_timeout=15)
    sftp=client.open_sftp()
    old,plan={},{}
    changed=[]
    directory=""
    try:
        if run(client,"systemctl is-active "+SERVICE)!="active" or code_of(client,"/health")!="200":
            raise RuntimeError("Existing API unhealthy")
        if not handoff_ready(client):
            raise RuntimeError("Studio handoff not ready")
        for path in FILES:
            data=read(sftp,ROOT+"/"+path)
            if data is None: raise RuntimeError("Missing live file: "+path)
            old[path]=data
            plan[path]=merge_file(data,git_file(BASE,path),git_file(TARGET,path),path)
            compile(plan[path],path,"exec")
            print("file="+path+" before="+sha(data)+" after="+sha(plan[path]))
        verify_dependencies(sftp,plan)
        print(db_command(client,"check"))
        manifest=sha(json.dumps({p:[sha(old[p]),sha(plan[p])] for p in FILES},sort_keys=True).encode())
        print("REVIEW_PLAN_SHA256="+manifest)
        if not apply:
            print("READ_ONLY_PREFLIGHT_OK; production_untouched=yes")
            return
        if expected!=manifest:
            raise RuntimeError("Preflight manifest changed; refuse release")
        # Recheck live file hashes before any write and retain exact originals.
        if any(read(sftp,ROOT+"/"+p)!=old[p] for p in FILES):
            raise RuntimeError("Live files changed after preflight")
        directory=BACKUP_ROOT+"/"+str(time.time_ns())
        run(client,"umask 077; mkdir -p "+shlex.quote(directory))
        for i,path in enumerate(FILES):
            run(client,"cp -p "+shlex.quote(ROOT+"/"+path)+" "+shlex.quote(directory+"/"+str(i)+".py"))
        print(db_command(client,"backup",directory))
        sql=sql_statements(MIGRATION)
        print(db_command(client,"migrate",sql=sql))
        for path in FILES:
            if old[path]!=plan[path]:
                changed.append(path)
                put(sftp,ROOT+"/"+path,plan[path],sftp.stat(ROOT+"/"+path).st_mode&0o777)
        run(client,"cd "+ROOT+" && ./venv/bin/python -m py_compile "+" ".join(FILES))
        run(client,"cd "+ROOT+" && ./venv/bin/python -c 'import web.api.main; from database.models import StudioBookingRequest'")
        run(client,"systemctl restart "+SERVICE,timeout=90)
        wait_health(client)
        probe(client)
        for path in FILES:
            if read(sftp,ROOT+"/"+path)!=plan[path]:
                raise RuntimeError("Live file hash mismatch: "+path)
        print("BOOKING_RELEASE_OK="+TARGET+"; backup="+directory)
    except Exception:
        if changed:
            try:
                for path in changed:
                    run(client,"cp -p "+shlex.quote(directory+"/"+str(FILES.index(path))+".py")+" "+shlex.quote(ROOT+"/"+path))
                run(client,"systemctl restart "+SERVICE,timeout=90)
                wait_health(client)
                print("ROLLBACK_CODE_OK; additive migration retained; backup="+directory)
            except Exception:
                print("ROLLBACK_INCOMPLETE; backup="+directory)
        raise
    finally:
        sftp.close()
        client.close()

if __name__=="__main__":
    main()
