"""Read-only integration probe from live Growth container to actual BookingBot API."""
import json
import os
import shlex

import paramiko
from scripts.deploy_studio_backend import HOST,ROOT,PinnedKey,run

OWNER_ROWS=r"""
import asyncio,json
from sqlalchemy import select
from database.database import engine
from database.models import Business
async def main():
    async with engine.connect() as conn:
        rows=await conn.execute(select(Business.id,Business.owner_id).where(Business.is_active.is_(True)))
        print(json.dumps(dict(rows.all())))
    await engine.dispose()
asyncio.run(main())
"""

GROWTH_CHECK=r"""
import hashlib,json,os,sys
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.sso.models import StudioBusinessLink
from app.sso import access
from app.dispatcher.booking_confirm import _call
from app.api import dispatcher
from uuid import uuid4
owners=json.load(sys.stdin)
settings=get_settings()
with SessionLocal() as db:
    links=list(db.scalars(select(StudioBusinessLink)))
    matched=False
    for link in links:
        business=link.servgo_business_id
        actor=owners.get(str(business))
        if not actor:
            continue
        if access.servgo_role(settings,actor,business,fresh=True)!="owner":
            continue
        code,data=_call(settings,(actor,business),"booking-options")
        if code!=200 or not isinstance(data,dict) or data.get("business_id")!=business:
            continue
        assert data.get("timezone")=="Europe/Moscow"
        assert isinstance(data.get("services"),list) and isinstance(data.get("resources"),list)
        assert _call(settings,(actor,business),"booking-result",request_id=uuid4().hex)[0]==404
        matched=True
        break
    assert matched,"No verified live linked business catalogue"
print("GROWTH_TO_BOOKING_AUTHENTICATED_READ=ok; receipt_lookup=ok")
print("GROWTH_RELEASE_SHA="+str(os.getenv("RELEASE_SHA","unknown")))
print("DISPATCHER_ASSET_VERSION="+str(dispatcher.ASSET_VERSION))
for name in ("dispatcher.js","dispatcher.css","resource-widgets.js","resource-widgets.css"):
    print("LIVE_ASSET_SHA256 "+name+" "+hashlib.sha256((dispatcher.ASSETS/name).read_bytes()).hexdigest())
"""

STT_CHECK=r"""
import asyncio,sys,re
from app.api.voice import get_stt
from app.core.config import get_settings
from app.voice.silence import speech_text
async def main():
    audio=sys.stdin.buffer.read()
    assert len(audio)>1024
    stt=get_stt(get_settings())
    assert stt is not None,"STT not configured"
    result=await stt.transcribe(audio,filename="booking-smoke.wav",content_type="audio/wav",language="ru")
    text=speech_text(result).casefold()
    assert "завтр" in text and ("запис" in text or "перенес" in text),"Synthetic command not recognized"
    print("LIVE_STT_SYNTHETIC_COMMAND=ok; model="+result.model)
asyncio.run(main())
"""

def main():
    client=paramiko.SSHClient()
    client.set_missing_host_key_policy(PinnedKey())
    try:
        client.connect(HOST,username="root",password=os.environ["SERVGO_PASSWORD"],
            allow_agent=False,look_for_keys=False,timeout=15,banner_timeout=25,auth_timeout=15)
        owners=run(client,"cd "+ROOT+" && ./venv/bin/python -c "+shlex.quote(OWNER_ROWS))
        assert isinstance(json.loads(owners),dict)
        cmd="docker exec -i ai-growth-os-api-1 python -c "+shlex.quote(GROWTH_CHECK)
        print(run(client,cmd+" <<'JSON_OWNERS'\n"+owners+"\nJSON_OWNERS",timeout=100))
        # One synthetic test utterance, no real customer audio or mutations.
        if os.environ.get("SMOKE_AUDIO"):
            audio=open(os.environ["SMOKE_AUDIO"],"rb").read()
            stdin,stdout,_=client.exec_command("docker exec -i ai-growth-os-api-1 python -c "+shlex.quote(STT_CHECK),timeout=150)
            stdin.write(audio);stdin.flush();stdin.channel.shutdown_write()
            out=stdout.read().decode("utf-8","replace")
            if stdout.channel.recv_exit_status():
                raise RuntimeError("Live STT synthetic command check failed (no customer data sent)")
            print(out)
    finally:
        client.close()

if __name__=="__main__":
    main()
