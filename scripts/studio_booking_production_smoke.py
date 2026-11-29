"""Run deployed Studio booking routes on PostgreSQL, with rollback and no notifications.

No existing company or customer is used. HTTP runs in process, using the same
deployed handlers and ORM but a dependency-bound session inside a transaction.
The real database is never committed; PostgreSQL sequences may advance.
"""
import asyncio
from datetime import datetime,time,timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock,patch
import os
import secrets

import httpx
from fastapi import FastAPI
from sqlalchemy import select,text
from sqlalchemy.ext.asyncio import AsyncSession
from database.database import engine
from database.models import Booking,Business,Employee,Service,StudioBookingRequest,User
from web.api.routes import studio_schedule,admin
from web.api.database import get_db

async def main():
    key=secrets.token_hex(32)
    ids=[]
    tag="studio-smoke-"+uuid4().hex
    notify=AsyncMock()
    async with engine.connect() as conn:
        outer=await conn.begin()
        try:
            async with AsyncSession(bind=conn,expire_on_commit=False,join_transaction_mode="create_savepoint") as db:
                owner=User(telegram_id=-secrets.randbelow(2**60)-1,full_name=tag)
                stranger=User(telegram_id=-secrets.randbelow(2**60)-1,full_name=tag)
                db.add_all([owner,stranger]);await db.flush()
                business=Business(owner_id=owner.id,name=tag,business_type="salon",is_active=True,
                    working_hours_start=time(9),working_hours_end=time(18),booking_interval_minutes=30,
                    legal_documents_enabled=False,prepayment_enabled=False)
                db.add(business);await db.flush()
                master=Employee(business_id=business.id,name="Smoke master",role="master",is_active=True)
                first=Service(business_id=business.id,name="Smoke service A",duration_minutes=60,price=1000)
                second=Service(business_id=business.id,name="Smoke service B",duration_minutes=90,price=1500)
                db.add_all([master,first,second]);await db.flush()
                ids=[owner.id,stranger.id,business.id]
                bid=business.id
                day=(datetime.now(ZoneInfo("Europe/Moscow")).date()+timedelta(days=3)).isoformat()
                # Real HTTP parsing, dependencies, signature and transaction semantics.
                app=FastAPI()
                app.include_router(studio_schedule.router)
                async def dependency():
                    yield db
                app.dependency_overrides[get_db]=dependency
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
                    headers={"X-Studio-Key":key}
                    params={"business_id":bid,"user_id":owner.id}
                    async def post(route,payload,**kwargs):
                        res=await client.post("/internal/studio/"+route,json=payload,
                            headers=headers,params=kwargs.get("params",params))
                        if res.status_code!=200:
                            raise RuntimeError(route+" returned "+str(res.status_code))
                        return res.json()
                    async def get(route,extra):
                        res=await client.get("/internal/studio/"+route,params={**params,**extra},headers=headers)
                        if res.status_code!=200:
                            raise RuntimeError(route+" returned "+str(res.status_code))
                        return res.json()
                    async def operation(prefix,choice):
                        prev=await post(prefix+"-preview",choice)
                        request={**choice,"request_id":uuid4().hex,
                            "fingerprint":prev["fingerprint"],"expires_at":prev["expires_at"]}
                        result=await post(prefix+"-confirm",request)
                        assert await post(prefix+"-confirm",request)==result
                        assert await get(prefix+"-result",{"request_id":request["request_id"]})==result
                        assert outer.is_active
                        return result
                    with patch.dict(os.environ,{"STUDIO_INTERNAL_KEY":key}), \
                         patch.object(admin,"notify_manual_visit",notify), \
                         patch.object(admin,"notify_admin_reschedule",notify), \
                         patch.object(admin,"notify_admin_status",notify):
                        # User with no right cannot read the synthetic tenant.
                        forbidden=await client.get("/internal/studio/booking-options",
                            params={**params,"user_id":stranger.id},headers=headers)
                        assert forbidden.status_code==403
                        contact=await post("booking-contacts/new",{"name":"Smoke contact","phone":"+12025550123"})
                        contact_key=contact["contact_key"]
                        assert contact_key.startswith("m:")
                        options=await get("booking-options",{"day":day,"service_id":first.id,"resource_id":master.id})
                        assert "10:00" in options["slots"][0]["times"]
                        result=await operation("booking",{"contact_key":contact_key,"service_id":first.id,
                            "resource_id":master.id,"day":day,"time":"10:00"})
                        visit=result["booking_id"]
                        print("create_and_replay=ok")
                        rows=await get("booking-move-list",{"contact_key":contact_key,"day":day})
                        assert [r["booking_id"] for r in rows["bookings"]]==[visit]
                        await operation("booking-move",{"booking_id":visit,"resource_id":master.id,
                            "day":day,"time":"11:00"})
                        print("move_and_replay=ok")
                        await operation("booking-service",{"booking_id":visit,"service_id":second.id})
                        row=await db.get(Booking,visit,populate_existing=True)
                        assert row.service_id==second.id and row.resource_duration_minutes==90 and row.estimated_price==1500
                        print("service_change_and_replay=ok")
                        await operation("booking-cancel",{"booking_id":visit})
                        row=await db.get(Booking,visit,populate_existing=True)
                        assert row.status=="cancelled"
                        options=await get("booking-options",{"day":day,"service_id":first.id,"resource_id":master.id})
                        assert "11:00" in options["slots"][0]["times"]
                        assert notify.await_count==3
                        print("cancel_and_replay=ok; freed_slot=ok; notifications_mocked=yes")
                        # Check real PG advisory lock from independent connection.
                        from database.booking_safety import lock_resource_days
                        from datetime import date
                        target=date.fromisoformat(day)
                        await lock_resource_days(db,master.id,[target])
                        async with engine.connect() as contender:
                            value=await contender.scalar(text("SELECT pg_try_advisory_xact_lock(:rid,:day)"),
                                {"rid":master.id,"day":target.toordinal()})
                            assert value is False
                            await contender.rollback()
                        print("postgres_advisory_contention=ok")
        finally:
            if not outer.is_active:
                raise RuntimeError("Outer transaction was consumed")
            await outer.rollback()
    async with engine.connect() as conn:
        assert await conn.scalar(select(Business.id).where(Business.id==ids[2])) is None
        assert await conn.scalar(select(User.id).where(User.id.in_(ids[:2])).limit(1)) is None
        assert await conn.scalar(select(StudioBookingRequest.request_id).where(
            StudioBookingRequest.business_id==ids[2]).limit(1)) is None
    await engine.dispose()
    print("PRODUCTION_BOOKING_TRANSACTION_SMOKE_OK; test_rows_rolled_back=yes")

if __name__=="__main__":
    asyncio.run(main())
