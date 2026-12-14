"""Read-only schedule for the studio dispatcher: who may ask, what is returned, what is not."""
import os
os.environ.setdefault('BOT_TOKEN', 'test-token')
os.environ.setdefault('DATABASE_URL', 'sqlite+aiosqlite:///:memory:')

import unittest
from datetime import date, datetime, time, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import StaticPool

from database.models import Base, Booking, Business, Employee, Service, User
from web.api.database import get_db
from web.api.routes import studio_schedule, studio_sso

SSO = 's' * 40
KEY = 'k' * 40


class StudioScheduleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {'STUDIO_SSO_SECRET': SSO, 'STUDIO_INTERNAL_KEY': KEY})
        self.env.start()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:', poolclass=StaticPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.today = datetime.now(ZoneInfo('Europe/Moscow')).date()
        self.day = self.today + timedelta(days=3)
        async with self.sessions() as db:
            owner = User(telegram_id=1, full_name='Владелец')
            stranger = User(telegram_id=2, full_name='Чужой')
            client_a = User(telegram_id=3, full_name='Анна Петрова', phone='+79990000001', email='anna@example.com')
            client_b = User(telegram_id=4, full_name='Борис Иванов', phone='+79990000002')
            db.add_all([owner, stranger, client_a, client_b]); await db.flush()
            business = Business(owner_id=owner.id, name='Салон', business_type='salon', is_active=True,
                                working_hours_start=time(10, 0), working_hours_end=time(14, 0),
                                break_start=time(12, 0), break_end=time(13, 0), booking_interval_minutes=60)
            other = Business(owner_id=owner.id, name='Другой', business_type='salon', is_active=True,
                             working_hours_start=time(10, 0), working_hours_end=time(14, 0))
            db.add_all([business, other]); await db.flush()
            service = Service(business_id=business.id, name='Стрижка', duration_minutes=60, price=1500)
            other_service = Service(business_id=other.id, name='Чужая услуга', duration_minutes=60)
            master = Employee(business_id=business.id, name='Мария', role='master', is_active=True)
            admin = Employee(business_id=business.id, name='Админ', role='administrator', is_active=True)
            db.add_all([service, other_service, master, admin]); await db.flush()
            db.add_all([
                Booking(business_id=business.id, client_id=client_a.id, service_id=service.id, employee_id=master.id,
                        booking_date=self.day, booking_time=time(10, 0), status='confirmed',
                        resource_duration_minutes=60, estimated_price=1500, notes='секретная заметка'),
                Booking(business_id=business.id, client_id=client_b.id, service_id=service.id, employee_id=master.id,
                        booking_date=self.day, booking_time=time(11, 0), status='cancelled', resource_duration_minutes=60),
                Booking(business_id=business.id, client_id=client_b.id, service_id=service.id, employee_id=master.id,
                        booking_date=self.day + timedelta(days=30), booking_time=time(10, 0), status='confirmed',
                        resource_duration_minutes=60),
                Booking(business_id=other.id, client_id=client_a.id, service_id=other_service.id,
                        booking_date=self.day, booking_time=time(10, 0), status='confirmed', resource_duration_minutes=60),
            ])
            await db.commit()
            self.owner_id, self.stranger_id = owner.id, stranger.id
            self.business_id, self.other_id, self.master_id = business.id, other.id, master.id
        app = FastAPI()
        app.include_router(studio_schedule.router)
        from web.api.routes import admin_voice
        app.include_router(admin_voice.router)

        async def session():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = session
        self.client = TestClient(app)
        from web.api.booking_contract import BOOKING_OPERATIONS
        contracts = {(op.method, op.path): op for op in BOOKING_OPERATIONS}

        def check_contract(response):
            # Validate the actual HTTP JSON, even for JSONResponse endpoints
            # that bypass FastAPI's automatic response validation.
            operation = contracts.get((response.request.method, response.request.url.path))
            if operation is not None and response.status_code == 200:
                response.read()
                data = response.json()
                checked = operation.output_model.model_validate(data)
                self.assertEqual(checked.model_dump(mode="json"), data)
                self.assertEqual(response.headers["cache-control"], "private, no-store")

        self.client.event_hooks["response"].append(check_contract)

    async def asyncTearDown(self):
        self.client.close(); await self.engine.dispose(); self.env.stop()

    def ask(self, user_id=None, business_id=None, key=KEY, **extra):
        params = {'business_id': business_id or self.business_id, 'user_id': user_id or self.owner_id,
                  'date_from': self.day.isoformat(), 'date_to': self.day.isoformat(), **extra}
        if user_id == 0:
            del params['user_id']
        return self.client.get('/internal/studio/schedule', headers={'X-Studio-Key': key}, params=params)

    async def test_mcp_real_prepare_approval_and_replay(self):
        try:
            import mcp
        except ImportError:
            self.skipTest("MCP protocol CI installs the optional SDK")
        from cryptography.fernet import Fernet
        from web.api import booking_mcp
        from database.models import StudioBookingRequest
        async with self.sessions() as db:
            client = await db.scalar(select(User).where(User.telegram_id==3))
            service = await db.scalar(select(Service).where(Service.business_id==self.business_id))
            selection = {"contact_key":f"u:{client.id}","service_id":service.id,
                         "resource_id":self.master_id,"day":self.day.isoformat(),"time":"11:00"}
        with mock.patch.dict(os.environ, {"BOOKING_MCP_SIGNING_KEY":"m"*40,
                "BOOKING_MCP_APPROVAL_KEY":"a"*40,"BOOKING_MCP_PREVIEW_KEY":Fernet.generate_key().decode()}), \
             mock.patch.object(booking_mcp,"async_session",self.sessions), \
             mock.patch("web.api.routes.admin.notify_manual_visit",new_callable=mock.AsyncMock) as notify:
            scope = booking_mcp.ActorScope(self.owner_id,self.business_id)
            headers = {"Authorization":"Bearer "+booking_mcp.mint_token(scope),
                       "Accept":"application/json, text/event-stream","MCP-Protocol-Version":"2025-11-25"}
            with TestClient(booking_mcp.create_app(),base_url="http://127.0.0.1:8091") as transport:
                init = transport.post("/mcp",headers=headers,json={"jsonrpc":"2.0","id":1,
                    "method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},
                    "clientInfo":{"name":"integration","version":"1"}}})
                self.assertEqual(init.status_code,200,init.text)
                transport.post("/mcp",headers=headers,json={"jsonrpc":"2.0","method":"notifications/initialized"})
                prepared = transport.post("/mcp",headers=headers,json={"jsonrpc":"2.0","id":2,
                    "method":"tools/call","params":{"name":"prepare_booking","arguments":selection}})
                self.assertEqual(prepared.status_code,200,prepared.text)
                result = prepared.json()["result"]
                self.assertFalse(result.get("isError",False),result)
                displayed = result["structuredContent"]
                ref = displayed["operation_ref"]
                self.assertNotIn("fingerprint",displayed)
                async with self.sessions() as db:
                    self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),0)
                    self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),4)
                token = booking_mcp.mint_approval_token(scope,ref,"confirm",displayed=displayed)
                approval = {"Authorization":"Bearer "+token}
                body = {"operation_ref":ref}
                url = "/internal/booking-approval/confirm"
                response = transport.post(url,headers=approval,json=body)
                self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(transport.post(url,headers=approval,json=body).json(),response.json())
                receipt = transport.post("/internal/booking-approval/result",headers={
                    "Authorization":"Bearer "+booking_mcp.mint_approval_token(scope,ref,"result")},json=body)
                self.assertEqual(receipt.json(),response.json())
                self.assertEqual(notify.await_count,1)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),5)

    async def test_mcp_sdk_unix_socket_catalogue_and_real_owner_read(self):
        try:
            from mcp import Client
            from mcp.client.streamable_http import streamable_http_client
            import httpx2
        except ImportError:
            self.skipTest("MCP protocol CI installs the optional SDK")
        import asyncio
        import socket
        import tempfile
        import uvicorn
        from cryptography.fernet import Fernet
        from web.api import booking_mcp

        url = "http://127.0.0.1:8091/mcp"
        with tempfile.TemporaryDirectory() as directory, \
             socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener, \
             mock.patch.dict(os.environ, {"BOOKING_MCP_SIGNING_KEY": "m"*40,
                 "BOOKING_MCP_APPROVAL_KEY": "a"*40, "BOOKING_MCP_PREVIEW_KEY": Fernet.generate_key().decode()}), \
             mock.patch.object(booking_mcp, "async_session", self.sessions):
            path = directory + "/mcp.sock"
            listener.bind(path)
            listener.listen(16)
            server = uvicorn.Server(uvicorn.Config(
                booking_mcp.create_app(), log_level="error", lifespan="on"))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if task.done():
                            await task
                            self.fail("MCP server did not start")
                        await asyncio.sleep(.01)
                token = booking_mcp.mint_token(booking_mcp.ActorScope(self.owner_id, self.business_id))
                transport = httpx2.AsyncHTTPTransport(uds=path, trust_env=False)
                async with httpx2.AsyncClient(transport=transport, trust_env=False,
                        timeout=10.0, headers={"Authorization": "Bearer " + token}) as http:
                    async with Client(streamable_http_client(url, http_client=http)) as client:
                        result = await client.list_tools()
                        tools = getattr(result, "tools", result)
                        self.assertEqual(len(tools), 7)
                        self.assertEqual({tool.name for tool in tools}, set(booking_mcp.AGENT_OPERATIONS))
                        read = await client.call_tool("booking_options", arguments={})
                        self.assertFalse(read.is_error)
                        self.assertEqual(read.structured_content["business_id"], self.business_id)
                        self.assertEqual(len(read.structured_content["services"]), 1)
                        self.assertEqual(len(read.structured_content["resources"]), 1)
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=10)

    async def test_booking_contract_registry_matches_live_routes(self):
        from web.api.booking_contract import BOOKING_CONTRACT_VERSION, BOOKING_OPERATIONS
        from pydantic import ValidationError
        self.assertEqual(BOOKING_CONTRACT_VERSION, "1.0")
        schema = self.client.get("/openapi.json").json()
        self.assertEqual(len({op.name for op in BOOKING_OPERATIONS}), 16)
        self.assertEqual(len({(op.method,op.path) for op in BOOKING_OPERATIONS}), 16)
        for op in BOOKING_OPERATIONS:
            route = schema["paths"][op.path][op.method.lower()]
            ref = route["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            self.assertTrue(ref.endswith("/" + op.output_model.__name__), ref)
            if op.method == "POST":
                ref = route["requestBody"]["content"]["application/json"]["schema"]["$ref"]
                self.assertTrue(ref.endswith("/" + op.input_model.__name__), ref)
            else:
                params = {p["name"] for p in route["parameters"] if p["in"] == "query"}
                self.assertEqual(params, set(op.input_model.model_fields) | {"user_id","business_id"})
            self.assertNotIn("user_id", op.input_model.model_fields)
            self.assertNotIn("business_id", op.input_model.model_fields)
            with self.assertRaises(ValidationError):
                op.input_model.model_validate({"business_id": 999})
            if op.audience == "agent":
                self.assertIn(op.phase, ("read", "prepare"))
                self.assertFalse({"request_id","fingerprint","expires_at","phone"} & set(op.input_model.model_fields))
            else:
                self.assertIn(op.phase, ("private_contact","confirm","receipt"))
        self.assertNotIn(("GET","/internal/studio/schedule"),
                         {(op.method,op.path) for op in BOOKING_OPERATIONS})

    async def test_returns_the_days_bookings_with_client_contacts(self):
        body = self.ask().json()
        self.assertEqual([item['time'] for item in body['bookings']], ['10:00', '11:00'])
        first = body['bookings'][0]
        self.assertEqual((first['client_name'], first['client_phone'], first['client_email']),
                         ('Анна Петрова', '+79990000001', 'anna@example.com'))
        self.assertEqual((first['service'], first['resource'], first['price'], first['duration_minutes']),
                         ('Стрижка', 'Мария', 1500, 60))

    async def test_bookings_carry_client_id_and_creation_time(self):
        body = self.ask().json()['bookings']
        self.assertTrue(all(isinstance(item['client_id'], int) for item in body))
        self.assertEqual(len({item['client_id'] for item in body}), 2)
        self.assertTrue(all(item['created_at'] for item in body))
        datetime.fromisoformat(body[0]['created_at'])

    async def test_cancelled_bookings_are_included_with_their_status(self):
        statuses = {item['time']: item['status'] for item in self.ask().json()['bookings']}
        self.assertEqual(statuses, {'10:00': 'confirmed', '11:00': 'cancelled'})

    async def test_only_the_asked_period_and_only_this_business(self):
        body = self.ask().json()
        self.assertEqual({item['date'] for item in body['bookings']}, {self.day.isoformat()})
        self.assertNotIn('Чужая услуга', [item['service'] for item in body['bookings']])
        wide = self.ask(date_to=(self.day + timedelta(days=30)).isoformat()).json()
        self.assertEqual(len(wide['bookings']), 3)

    async def test_notes_and_telegram_ids_are_never_sent(self):
        text = self.ask().text
        self.assertNotIn('секретная заметка', text)
        self.assertNotIn('telegram', text.lower())

    async def test_wrong_or_missing_key_is_refused(self):
        self.assertEqual(self.ask(key='x' * 40).status_code, 403)
        self.assertEqual(self.ask(key='').status_code, 403)

    async def test_stranger_and_other_business_are_refused(self):
        self.assertEqual(self.ask(user_id=self.stranger_id).status_code, 403)
        # the owner owns both businesses, but a stranger asking for the other one is refused as well
        self.assertEqual(self.ask(user_id=self.stranger_id, business_id=self.other_id).status_code, 403)

    async def test_without_a_person_the_key_alone_is_enough_for_a_linked_company(self):
        self.assertEqual(self.ask(user_id=0).status_code, 200)
        self.assertEqual(self.ask(user_id=0, key='x' * 40).status_code, 403)

    async def test_unknown_business_is_not_found(self):
        self.assertEqual(self.ask(user_id=0, business_id=9999).status_code, 404)

    async def test_off_without_secrets(self):
        with mock.patch.dict(os.environ, {'STUDIO_INTERNAL_KEY': ''}):
            self.assertEqual(self.ask().status_code, 503)

    async def test_reversed_period_is_rejected(self):
        response = self.ask(date_from=self.day.isoformat(), date_to=(self.day - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 422)

    async def test_resources_are_masters_not_administrators(self):
        self.assertEqual([item['name'] for item in self.ask().json()['resources']], ['Мария'])

    async def test_working_hours_and_today_come_from_the_platform(self):
        body = self.ask().json()
        self.assertEqual((body['working_hours'], body['break_hours'], body['step_minutes']), ('10:00–14:00', '12:00–13:00', 60))
        self.assertEqual(body['today'], self.today.isoformat())

    async def test_free_slots_use_the_platform_slot_logic(self):
        """10:00 is booked, 11:00 was cancelled (free again), 12:00 is the break, 13:00 is free."""
        body = self.ask(with_slots=True).json()
        self.assertEqual(len(body['free_slots']), 1)
        slot = body['free_slots'][0]
        self.assertEqual((slot['date'], slot['resource']), (self.day.isoformat(), 'Мария'))
        self.assertEqual(slot['times'], ['11:00', '13:00'])

    async def test_hall_with_a_minimum_rental_time_still_has_free_windows(self):
        """Step 60 minutes, minimum 120: windows of 120 minutes are looked for, not none at all."""
        async with self.sessions() as db:
            (await db.get(Employee, self.master_id)).min_booking_minutes = 120
            (await db.get(Business, self.business_id)).working_hours_end = time(18, 0)
            await db.commit()
        slot = self.ask(with_slots=True).json()['free_slots'][0]
        self.assertEqual(slot['times'], ['13:00', '14:00', '15:00', '16:00'])

    async def test_add_ons_are_marked_as_not_taking_time(self):
        async with self.sessions() as db:
            booking = (await db.scalars(select(Booking).where(Booking.status == 'confirmed').order_by(Booking.id))).first()
            booking.occupies_resource = False
            await db.commit()
        rows = {item['time']: item for item in self.ask().json()['bookings']}
        self.assertFalse(rows['10:00']['occupies_resource'])
        self.assertTrue(rows['11:00']['occupies_resource'])

    async def test_no_slots_unless_asked(self):
        self.assertEqual(self.ask().json()['free_slots'], [])

    async def test_it_changes_nothing(self):
        async with self.sessions() as db:
            before = await db.scalar(select(func.count()).select_from(Booking))
        self.ask(with_slots=True)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)), before)

    async def test_business_without_masters_gets_one_business_wide_row_per_day(self):
        async with self.sessions() as db:
            (await db.get(Employee, self.master_id)).is_active = False
            await db.commit()
        body = self.ask(with_slots=True).json()
        self.assertEqual(body['resources'], [])
        self.assertEqual(len(body['free_slots']), 1)
        self.assertIsNone(body['free_slots'][0]['resource_id'])


    async def test_booking_options_are_service_specific_and_private(self):
        def options(**extra):
            return self.client.get("/internal/studio/booking-options",headers={"X-Studio-Key":KEY},
                params={"business_id":self.business_id,"user_id":self.owner_id,"day":self.day.isoformat(),**extra})
        catalogue = options(service_query="СТРИЖКА")
        self.assertEqual(catalogue.status_code,200)
        self.assertEqual(catalogue.headers["cache-control"],"private, no-store")
        result = catalogue.json()
        self.assertEqual([s["name"] for s in result["services"]],["Стрижка"])
        self.assertEqual([r["name"] for r in result["resources"]],["Мария"])
        self.assertEqual(result["slots"],[])
        sid = result["services"][0]["id"]
        available = options(service_id=sid,resource_id=self.master_id)
        self.assertEqual(available.status_code,200)
        self.assertEqual(len(available.json()["slots"]), 1)
        slots = available.json()["slots"][0]
        self.assertEqual(slots["resource_id"], self.master_id)
        self.assertEqual(slots["times"][:3], ["11:00", "12:00", "13:00"])
        self.assertIn("11:15", slots["times"])
        self.assertLess(slots["times"].index("11:15"), slots["times"].index("00:00"))
        self.assertNotIn("10:30", slots["times"])
        self.assertNotIn("09:59", slots["times"])
        self.assertNotIn("anna@example.com",available.text)
        self.assertNotIn("Анна Петрова",available.text)
        self.assertEqual(options(user_id=self.stranger_id).status_code,403)
        self.assertEqual(options(resource_id=999999).status_code,404)
        self.assertEqual(options(service_id=999999).status_code,404)
        self.assertEqual(options(day=(self.today-timedelta(days=1)).isoformat()).status_code,422)
        missing = self.client.get("/internal/studio/booking-options",headers={"X-Studio-Key":KEY},
                                  params={"business_id":self.business_id})
        self.assertEqual(missing.status_code,422)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),4)
            business = await db.get(Business,self.business_id)
            business.studio_admin_access = True
            db.add(Employee(business_id=self.business_id,name="Оператор",role="administrator",
                            telegram_id=2,is_active=True))
            await db.commit()
        self.assertEqual(options(user_id=self.stranger_id,service_id=sid).status_code,200)
        async with self.sessions() as db:
            (await db.get(Business,self.business_id)).studio_admin_access = False
            await db.commit()
        self.assertEqual(options(user_id=self.stranger_id).status_code,403)


    async def test_complex_booking_options_preserve_public_slot_policy(self):
        async with self.sessions() as db:
            business = await db.get(Business, self.business_id)
            business.prepayment_enabled = True
            sid = await db.scalar(select(Service.id).where(Service.business_id == self.business_id))
            await db.commit()
        response = self.client.get("/internal/studio/booking-options", headers={"X-Studio-Key":KEY},
            params={"business_id":self.business_id,"user_id":self.owner_id,
                    "day":self.day.isoformat(),"service_id":sid,"resource_id":self.master_id})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["slots"][0]["times"],["11:00","13:00"])

    async def test_admin_voice_and_manual_share_off_grid_availability(self):
        from database.models import EmployeeDayOff
        from web.api.routes.client import get_slots
        from database.booking_safety import resource_overlap_exists
        from web.api.routes.admin import insert_manual_visit
        from web.api.schemas import ManualBookingIn
        from fastapi import HTTPException
        async with self.sessions() as db:
            client = await db.scalar(select(User).where(User.telegram_id == 3))
            service = await db.scalar(select(Service).where(Service.business_id == self.business_id))
            master = await db.get(Employee, self.master_id)
            master.min_booking_minutes = 120
            db.add(EmployeeDayOff(employee_id=self.master_id, date=self.day))
            await db.commit()
            sid, cid = service.id, client.id
            public = await get_slots(business_id=self.business_id, date=self.day,
                service_id=sid, employee_id=self.master_id, duration_minutes=None,
                include_unavailable=False, exclude_booking_id=None, db=db)
            self.assertEqual(public, [])
            self.assertFalse(await resource_overlap_exists(db, employee_id=self.master_id,
                booking_date=self.day, booking_time=time(11, 15), duration_minutes=60, acquire_lock=False))
        params = {"business_id":self.business_id, "user_id":self.owner_id}
        headers = {"X-Studio-Key":KEY}
        query = {**params,"day":self.day.isoformat(),"service_id":sid,"resource_id":self.master_id}
        options = self.client.get("/internal/studio/booking-options",params=query,headers=headers)
        self.assertEqual(options.status_code, 200, options.text)
        self.assertIn("11:15", options.json()["slots"][0]["times"])
        self.assertNotIn("10:30", options.json()["slots"][0]["times"])
        choice = {"contact_key":f"u:{cid}","service_id":sid,"resource_id":self.master_id,
                  "day":self.day.isoformat(),"time":"11:15"}
        def post(path, body):
            return self.client.post("/internal/studio/"+path,params=params,headers=headers,json=body)
        self.assertEqual(post("booking-preview",{**choice,"time":"10:30"}).status_code,409)
        preview = post("booking-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        commit = {**choice,"fingerprint":preview.json()["fingerprint"],
                  "expires_at":preview.json()["expires_at"],"request_id":"d"*32}
        with mock.patch("web.api.routes.admin.notify_manual_visit",new_callable=mock.AsyncMock):
            receipt = post("booking-confirm",commit)
        self.assertEqual(receipt.status_code,200,receipt.text)
        async with self.sessions() as db:
            saved = await db.get(Booking,receipt.json()["booking_id"])
            self.assertEqual(saved.booking_time,time(11,15))
            self.assertTrue(await resource_overlap_exists(db, employee_id=self.master_id,
                booking_date=self.day, booking_time=time(11,16), duration_minutes=60, acquire_lock=False))
        after = self.client.get("/internal/studio/booking-options",params=query,headers=headers)
        self.assertNotIn("11:15",after.json()["slots"][0]["times"])
        self.assertEqual(post("booking-preview",choice).status_code,409)
        # A manual insert cannot reserve the interval after the voice write.
        # Conversely a manual insert blocks a subsequent voice preview.
        async with self.sessions() as db:
            data = ManualBookingIn(business_id=self.business_id,service_id=sid,
                employee_id=self.master_id,date=self.day,time="11:16",client_name="Fixture")
            with self.assertRaises(HTTPException) as conflict:
                await insert_manual_visit(db,data,await db.get(User,cid),await db.get(Service,sid),
                    [self.day],time(11,16))
            self.assertEqual(conflict.exception.status_code,409)
            data = data.model_copy(update={"time":"12:15"})
            await insert_manual_visit(db,data,await db.get(User,cid),await db.get(Service,sid),
                [self.day],time(12,15))
            await db.commit()
        self.assertEqual(post("booking-preview",{**choice,"time":"12:15"}).status_code,409)

    async def test_studio_booking_confirmation_and_receipt(self):
        from database.models import StudioBookingRequest
        async with self.sessions() as db:
            client = await db.scalar(select(User).where(User.telegram_id==3))
            service = await db.scalar(select(Service).where(Service.business_id==self.business_id))
            choice={"contact_key":f"u:{client.id}","service_id":service.id,"resource_id":self.master_id,
                    "day":self.day.isoformat(),"time":"11:00"}
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        def post(path,body,query=params):
            return self.client.post("/internal/studio/"+path,params=query,headers=headers,json=body)
        preview=post("booking-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertNotIn("anna@example.com",preview.text)
        self.assertNotIn("+79990000001",preview.text)
        commit={**choice,"fingerprint":preview.json()["fingerprint"],"request_id":"a"*32,
                "expires_at":preview.json()["expires_at"]}
        with mock.patch("web.api.routes.studio_schedule.clock.time",return_value=commit["expires_at"]):
            self.assertEqual(post("booking-confirm",commit).status_code,410)
        async with self.sessions() as db:
            (await db.get(Service,choice["service_id"])).price=1600
            await db.commit()
        self.assertEqual(post("booking-confirm",commit).status_code,409)
        async with self.sessions() as db:
            (await db.get(Service,choice["service_id"])).price=1500
            await db.commit()
        self.assertEqual(post("booking-confirm",{**commit,"fingerprint":"b"*64}).status_code,409)
        self.assertEqual(post("booking-confirm",commit,{**params,"user_id":self.stranger_id}).status_code,403)
        async with self.sessions() as db:
            business=await db.get(Business,self.business_id)
            business.studio_admin_access=True
            db.add(Employee(business_id=self.business_id,name="Оператор",role="administrator",
                            telegram_id=2,is_active=True))
            await db.commit()
        admin_params={**params,"user_id":self.stranger_id}
        admin_preview=post("booking-preview",choice,admin_params)
        self.assertEqual(admin_preview.status_code,200,admin_preview.text)
        admin_commit={**choice,"fingerprint":admin_preview.json()["fingerprint"],
                      "expires_at":admin_preview.json()["expires_at"],"request_id":"c"*32}
        async with self.sessions() as db:
            (await db.get(Business,self.business_id)).studio_admin_access=False
            await db.commit()
        self.assertEqual(post("booking-confirm",admin_commit,admin_params).status_code,403)

        # A second card was prepared while the same slot was free. Its different
        # request ID must not permit a second visit after the first commit.
        competing_preview=post("booking-preview",choice)
        self.assertEqual(competing_preview.status_code,200,competing_preview.text)
        competing={**choice,"fingerprint":competing_preview.json()["fingerprint"],
                   "expires_at":competing_preview.json()["expires_at"],"request_id":"f"*32}
        with mock.patch("web.api.routes.admin.notify_manual_visit",new_callable=mock.AsyncMock) as notify:
            confirmed=post("booking-confirm",commit)
            self.assertEqual(confirmed.status_code,200,confirmed.text)
            self.assertEqual(post("booking-confirm",commit).json(),confirmed.json())
            self.assertEqual(post("booking-confirm",competing).status_code,409)
            self.assertEqual(post("booking-confirm",{**commit,"time":"13:00"}).status_code,409)
            with mock.patch("web.api.routes.studio_schedule.clock.time",return_value=commit["expires_at"]):
                self.assertEqual(post("booking-confirm",commit).json(),confirmed.json())
            self.assertEqual(notify.await_count,1)
        receipt=self.client.get("/internal/studio/booking-result",params={**params,"request_id":"a"*32},headers=headers)
        self.assertEqual(receipt.json(),confirmed.json())
        self.assertEqual(post("booking-preview",choice).status_code,409)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)
            booking=await db.get(Booking,confirmed.json()["booking_id"])
            self.assertEqual((booking.client_id,booking.status,booking.employee_id),
                             (client.id,"confirmed",self.master_id))
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),5)


    async def test_new_contact_first_booking_preserves_crm_and_receipt(self):
        from database.models import CRMContact, StudioBookingRequest
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        def post(path,body,query=params):
            return self.client.post("/internal/studio/"+path,params=query,headers=headers,json=body)
        new={"name":"Новый клиент","phone":"+7 (999) 111-22-33"}
        self.assertEqual(post("booking-contacts/new",new,{**params,"user_id":self.stranger_id}).status_code,403)
        self.assertEqual(post("booking-contacts/new",{"name":"Дубликат","phone":"89990000001"}).status_code,409)
        created=post("booking-contacts/new",new)
        self.assertEqual(created.status_code,200,created.text)
        key=created.json()["contact_key"]
        self.assertTrue(key.startswith("m:"))
        self.assertNotIn("9991112233",created.text)
        self.assertEqual(post("booking-contacts/new",new).status_code,409)
        async with self.sessions() as db:
            meta=await db.get(CRMContact,int(key[2:]))
            self.assertIsNone(meta.user_id)
            meta.notes="Сохранить заметку"
            service=await db.scalar(select(Service).where(Service.business_id==self.business_id))
            choice={"contact_key":key,"service_id":service.id,"resource_id":self.master_id,
                    "day":self.day.isoformat(),"time":"11:00"}
            await db.commit()
        preview=post("booking-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertNotIn("9991112233",preview.text)
        commit={**choice,"fingerprint":preview.json()["fingerprint"],"expires_at":preview.json()["expires_at"],
                "request_id":"d"*32}
        with mock.patch("web.api.routes.admin.notify_manual_visit",new_callable=mock.AsyncMock) as notify:
            confirmed=post("booking-confirm",commit)
            self.assertEqual(confirmed.status_code,200,confirmed.text)
            self.assertEqual(post("booking-confirm",commit).json(),confirmed.json())
            self.assertEqual(notify.await_count,1)
        async with self.sessions() as db:
            meta=await db.get(CRMContact,int(key[2:]))
            booking=await db.get(Booking,confirmed.json()["booking_id"])
            user=await db.get(User,meta.user_id)
            self.assertEqual(meta.notes,"Сохранить заметку")
            self.assertEqual(user.phone,"+79991112233")
            self.assertEqual(booking.client_id,user.id)
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)
            self.assertEqual(await db.scalar(select(func.count()).select_from(CRMContact)),1)

        listing=self.client.get("/internal/studio/booking-move-list",
            params={**params,"contact_key":key,"day":self.day.isoformat()},headers=headers)
        self.assertEqual(listing.status_code,200,listing.text)
        self.assertEqual([r["booking_id"] for r in listing.json()["bookings"]],[confirmed.json()["booking_id"]])
        other=self.client.get("/internal/studio/booking-move-list",
            params={**params,"business_id":self.other_id,"contact_key":key,"day":self.day.isoformat()},headers=headers)
        self.assertEqual(other.status_code,200,other.text)
        self.assertEqual(other.json()["bookings"],[])


    async def test_studio_move_exact_booking_and_receipt(self):
        from database.models import StudioBookingRequest
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        def post(path,body,query=params):
            return self.client.post("/internal/studio/"+path,params=query,headers=headers,json=body)
        async with self.sessions() as db:
            b=await db.scalar(select(Booking).where(Booking.business_id==self.business_id,
                Booking.booking_date==self.day,Booking.status=="confirmed"))
            bid=b.id
            old_version=b.version
            foreign=await db.scalar(select(Booking.id).where(Booking.business_id==self.other_id))
        listing=self.client.get("/internal/studio/booking-move-list",params={**params,"day":self.day.isoformat()},headers=headers)
        self.assertEqual(listing.status_code,200,listing.text)
        self.assertEqual([x["booking_id"] for x in listing.json()["bookings"]],[bid])
        self.assertNotIn("anna@example.com",listing.text)
        self.assertNotIn("+79990000001",listing.text)
        choice={"booking_id":bid,"resource_id":self.master_id,"day":self.day.isoformat(),"time":"13:00"}
        self.assertEqual(post("booking-move-preview",{**choice,"booking_id":foreign}).status_code,404)
        self.assertEqual(post("booking-move-preview",{**choice,"time":"12:00"}).status_code,409)
        preview=post("booking-move-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()["old"]["time"],"10:00")
        commit={**choice,"fingerprint":preview.json()["fingerprint"],
                "expires_at":preview.json()["expires_at"],"request_id":"e"*32}
        self.assertEqual(post("booking-move-confirm",commit,{**params,"user_id":self.stranger_id}).status_code,403)
        self.assertEqual(post("booking-move-confirm",{**commit,"fingerprint":"f"*64}).status_code,409)
        async with self.sessions() as db:
            b=await db.get(Booking,bid)
            b.version+=1
            await db.commit()
        self.assertEqual(post("booking-move-confirm",commit).status_code,409)
        preview=post("booking-move-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        commit.update(fingerprint=preview.json()["fingerprint"],expires_at=preview.json()["expires_at"])
        with mock.patch("web.api.routes.admin.notify_admin_reschedule",new_callable=mock.AsyncMock) as notify:
            result=post("booking-move-confirm",commit)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(post("booking-move-confirm",commit).json(),result.json())
            self.assertEqual(notify.await_count,1)
            self.assertEqual(post("booking-move-confirm",{**commit,"time":"11:00"}).status_code,409)
        receipt=self.client.get("/internal/studio/booking-move-result",
            params={**params,"request_id":"e"*32},headers=headers)
        self.assertEqual(receipt.json(),result.json())
        wrong=self.client.get("/internal/studio/booking-result",
            params={**params,"request_id":"e"*32},headers=headers)
        self.assertEqual(wrong.status_code,404)
        async with self.sessions() as db:
            b=await db.get(Booking,bid)
            self.assertEqual(b.booking_time,time(13,0))
            self.assertEqual(b.version,old_version+2)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),4)
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)


    async def test_studio_cancel_exact_booking_and_receipt(self):
        from database.models import StudioBookingRequest
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        def post(path,body,query=params):
            return self.client.post("/internal/studio/"+path,params=query,headers=headers,json=body)
        async with self.sessions() as db:
            b=await db.scalar(select(Booking).where(Booking.business_id==self.business_id,
                Booking.booking_date==self.day,Booking.status=="confirmed"))
            bid=b.id
            old_version=b.version
            foreign=await db.scalar(select(Booking.id).where(Booking.business_id==self.other_id))
        choice={"booking_id":bid}
        self.assertEqual(post("booking-cancel-preview",{"booking_id":foreign}).status_code,404)
        self.assertEqual(post("booking-cancel-preview",choice,{**params,"user_id":self.stranger_id}).status_code,403)
        preview=post("booking-cancel-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertNotIn("+79990000001",preview.text)
        self.assertNotIn("anna@example.com",preview.text)
        commit={**choice,"fingerprint":preview.json()["fingerprint"],
                "expires_at":preview.json()["expires_at"],"request_id":"f"*32}
        with mock.patch("web.api.routes.studio_schedule.clock.time",return_value=commit["expires_at"]):
            self.assertEqual(post("booking-cancel-confirm",commit).status_code,410)
        async with self.sessions() as db:
            (await db.get(Booking,bid)).version+=1
            await db.commit()
        self.assertEqual(post("booking-cancel-confirm",commit).status_code,409)
        preview=post("booking-cancel-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        commit.update(fingerprint=preview.json()["fingerprint"],expires_at=preview.json()["expires_at"])
        with mock.patch("web.api.routes.admin.notify_admin_status",new_callable=mock.AsyncMock) as notify:
            result=post("booking-cancel-confirm",commit)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(post("booking-cancel-confirm",commit).json(),result.json())
            self.assertEqual(notify.await_count,1)
            self.assertEqual(post("booking-cancel-confirm",{**commit,"booking_id":foreign}).status_code,409)
        receipt=self.client.get("/internal/studio/booking-cancel-result",
            params={**params,"request_id":"f"*32},headers=headers)
        self.assertEqual(receipt.json(),result.json())
        self.assertEqual(self.client.get("/internal/studio/booking-move-result",
            params={**params,"request_id":"f"*32},headers=headers).status_code,404)
        self.assertEqual(post("booking-cancel-preview",choice).status_code,409)
        options=self.client.get("/internal/studio/booking-options",params={**params,
            "day":self.day.isoformat(),"service_id":preview.json()["old"]["service_id"]},headers=headers)
        self.assertEqual(options.status_code,200,options.text)
        self.assertIn("10:00",options.json()["slots"][0]["times"])
        async with self.sessions() as db:
            b=await db.get(Booking,bid)
            self.assertEqual(b.status,"cancelled")
            self.assertEqual(b.version,old_version+2)
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),4)
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)


    async def test_review_move_cancel_refuse_started_and_financial_visits(self):
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        async with self.sessions() as db:
            b=await db.scalar(select(Booking).where(Booking.business_id==self.business_id,
                Booking.booking_date==self.day,Booking.status=="confirmed"))
            bid=b.id
            b.price_requires_confirmation=True
            await db.commit()
        move={"booking_id":bid,"resource_id":self.master_id,"day":self.day.isoformat(),"time":"13:00"}
        cancel={"booking_id":bid}
        def post(op,body):
            return self.client.post("/internal/studio/"+op,params=params,headers=headers,json=body)
        for field,value in (("price_requires_confirmation",True),("prepayment_confirmed_at",datetime(2026,1,1)),
                            ("prepayment_requested_at",datetime(2026,1,1))):
            async with self.sessions() as db:
                b=await db.get(Booking,bid)
                setattr(b,field,value)
                await db.commit()
            self.assertEqual(post("booking-move-preview",move).status_code,422,field)
            self.assertEqual(post("booking-cancel-preview",cancel).status_code,422,field)
            async with self.sessions() as db:
                setattr(await db.get(Booking,bid),field,False if field=="price_requires_confirmation" else None)
                await db.commit()
        async with self.sessions() as db:
            b=await db.get(Booking,bid)
            b.booking_date=self.today
            b.booking_time=time(0,0)
            await db.commit()
        self.assertEqual(post("booking-move-preview",move).status_code,422)
        self.assertEqual(post("booking-cancel-preview",cancel).status_code,422)
        listing=self.client.get("/internal/studio/booking-move-list",
            params={**params,"booking_id":bid,"day":self.day.isoformat()},headers=headers)
        self.assertEqual(listing.status_code,422)


    async def test_studio_service_change_exact_quote_and_receipt(self):
        from database.models import StudioBookingRequest, EmployeeService
        params={"business_id":self.business_id,"user_id":self.owner_id}
        headers={"X-Studio-Key":KEY}
        def post(op,body,query=params):
            return self.client.post("/internal/studio/"+op,params=query,headers=headers,json=body)
        async with self.sessions() as db:
            b=await db.scalar(select(Booking).where(Booking.business_id==self.business_id,
                Booking.booking_date==self.day,Booking.status=="confirmed"))
            bid=b.id
            original_service=b.service_id
            version=b.version
            new=Service(business_id=self.business_id,name="Укладка",duration_minutes=90,price=2000)
            too_long=Service(business_id=self.business_id,name="Длинная услуга",duration_minutes=180,price=3000)
            db.add_all([new,too_long]); await db.flush()
            sid,too_long_id=new.id,too_long.id
            await db.commit()
        choice={"booking_id":bid,"service_id":sid}
        self.assertEqual(post("booking-service-preview",{**choice,"service_id":too_long_id}).status_code,409)
        self.assertEqual(post("booking-service-preview",{**choice,"service_id":original_service}).status_code,409)
        self.assertEqual(post("booking-service-preview",choice,{**params,"user_id":self.stranger_id}).status_code,403)
        preview=post("booking-service-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()["new"]["price"],2000)
        self.assertEqual(preview.json()["new"]["duration_minutes"],90)
        self.assertNotIn("+79990000001",preview.text)
        commit={**choice,"fingerprint":preview.json()["fingerprint"],
                "expires_at":preview.json()["expires_at"],"request_id":"7"*32}
        async with self.sessions() as db:
            (await db.get(Service,sid)).price=2100
            await db.commit()
        self.assertEqual(post("booking-service-confirm",commit).status_code,409)
        preview=post("booking-service-preview",choice)
        self.assertEqual(preview.status_code,200,preview.text)
        commit.update(fingerprint=preview.json()["fingerprint"],expires_at=preview.json()["expires_at"])
        result=post("booking-service-confirm",commit)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(post("booking-service-confirm",commit).json(),result.json())
        self.assertEqual(post("booking-service-confirm",{**commit,"service_id":too_long_id}).status_code,409)
        receipt=self.client.get("/internal/studio/booking-service-result",
            params={**params,"request_id":"7"*32},headers=headers)
        self.assertEqual(receipt.json(),result.json())
        self.assertEqual(self.client.get("/internal/studio/booking-result",
            params={**params,"request_id":"7"*32},headers=headers).status_code,404)
        async with self.sessions() as db:
            b=await db.get(Booking,bid)
            self.assertEqual((b.service_id,b.resource_duration_minutes,b.estimated_price,b.version),
                             (sid,90,2100,version+1))
            self.assertEqual(b.booking_time,time(10,0))
            self.assertEqual(await db.scalar(select(func.count()).select_from(StudioBookingRequest)),1)


    async def test_admin_voice_relay_scope_limits_and_no_booking_write(self):
        from web.api.deps import create_token
        from web.api.routes import admin_voice

        owner = {"Authorization": "Bearer " + create_token(self.owner_id)}
        stranger = {"Authorization": "Bearer " + create_token(self.stranger_id)}
        url = "/admin/schedule/voice"
        params = {"business_id": self.business_id}
        data = {"duration_ms": "1200", "selected_date": self.day.isoformat(),
                "employee_id": str(self.master_id)}
        files = {"audio": ("voice.webm", b"sample audio", "audio/webm")}

        with mock.patch.dict(os.environ, {"VOICE_API_KEY": ""}):
            self.assertEqual(self.client.get(url + "/capability", params=params, headers=owner).json(),
                             {"configured": False, "max_duration_ms": 60000})
            self.assertEqual(self.client.post(url + "/dictate", params=params, headers=owner,
                                              data=data, files=files).status_code, 503)

        with mock.patch.dict(os.environ, {"VOICE_API_KEY": "v" * 40}), mock.patch.object(
                admin_voice, "_recognize", new_callable=mock.AsyncMock,
                return_value={"text": "Запиши на стрижку", "empty": False}) as recognize:
            self.assertEqual(self.client.get(url + "/capability", params=params).status_code, 401)
            self.assertEqual(self.client.get(url + "/capability", params=params, headers=stranger).status_code, 403)
            self.assertEqual(self.client.post(url + "/dictate", params=params, headers=stranger,
                                              data=data, files=files).status_code, 403)
            self.assertEqual(self.client.post(url + "/dictate", params={ "business_id": self.other_id },
                                              headers=owner, data=data, files=files).status_code, 422)
            self.assertEqual(self.client.post(url + "/dictate", params=params, headers=owner,
                                              data={**data, "duration_ms": "60001"}, files=files).status_code, 422)
            self.assertEqual(self.client.post(url + "/dictate", params=params, headers=owner,
                                              data=data, files={"audio": ("text.txt", b"hi", "text/plain")}).status_code, 415)
            self.assertEqual(self.client.post(url + "/dictate", params=params, headers=owner,
                                              data=data, files={"audio": ("voice.webm", b"", "audio/webm")}).status_code, 422)
            with mock.patch.object(admin_voice, "MAX_BYTES", 4):
                self.assertEqual(self.client.post(url + "/dictate", params=params, headers=owner,
                                                  data=data, files=files).status_code, 413)
            recognize.assert_not_awaited()
            result = self.client.post(url + "/dictate", params=params, headers=owner, data=data, files=files)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {"text": "Запиши на стрижку", "empty": False})
            self.assertEqual(result.headers["cache-control"], "no-store")
            recognize.assert_awaited_once_with(b"sample audio", "audio/webm", self.owner_id,
                                              self.day, 1200, "v" * 40, ("Мария",), ("Стрижка",))
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)), 4)


    async def test_admin_dispatch_relay_injects_actor_and_rejects_foreign_context(self):
        from uuid import uuid4
        from web.api.deps import create_token
        from web.api.routes import admin_voice
        owner = {"Authorization": "Bearer " + create_token(self.owner_id)}
        stranger = {"Authorization": "Bearer " + create_token(self.stranger_id)}
        root = "/admin/schedule/dispatch/"
        params = {"business_id": self.business_id}
        surface = {"session_id": str(uuid4()), "selected_date": self.day.isoformat(),
                   "employee_id": self.master_id}
        body = {**surface, "text": "Запиши клиента", "mode": "voice", "client_key": str(uuid4())}
        with mock.patch.object(admin_voice, "_dispatch_call", new_callable=mock.AsyncMock,
                               return_value={"messages": []}) as relay:
            self.assertEqual(self.client.post(root + "messages", params=params, headers=stranger, json=body).status_code, 403)
            self.assertEqual(self.client.post(root + "messages", params=params, headers=owner,
                                             json={**body, "user_id": self.stranger_id}).status_code, 422)
            self.assertEqual(self.client.post(root + "messages", params={"business_id": self.other_id},
                                             headers=owner, json=body).status_code, 422)
            self.assertEqual(self.client.post(root + "confirm", params=params, headers=owner,
                                             json={**surface, "confirmation_id": "a"*32, "accept": True}).status_code, 422)
            relay.assert_not_awaited()
            result = self.client.post(root + "messages", params=params, headers=owner, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["cache-control"], "private, no-store")
            relay.assert_awaited_once()
            operation, payload, key = relay.await_args.args
            self.assertEqual((operation, payload["user_id"], payload["business_id"], key),
                             ("messages", self.owner_id, self.business_id, KEY))
            self.assertEqual(payload["session_id"], surface["session_id"])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)), 4)


    async def test_structured_dispatch_approval_and_receipt_relay(self):
        from uuid import uuid4
        from web.api.deps import create_token
        from web.api.routes import admin_voice
        owner = {"Authorization": "Bearer " + create_token(self.owner_id)}
        stranger = {"Authorization": "Bearer " + create_token(self.stranger_id)}
        root = "/admin/schedule/dispatch/"
        params = {"business_id": self.business_id}
        surface = {"session_id": str(uuid4()), "selected_date": self.day.isoformat(),
                   "employee_id": self.master_id}
        card = {"operation_ref": "sealed_ref", "business_id": self.business_id,
                "time": "12:00", "day": self.day.isoformat()}
        receipt = {"business_id": self.business_id, "booking_id": 9,
                   "request_id": "b"*32, "created": True}
        confirm = {**surface, "confirmation_id": "a"*32, "revision": 0,
                   "accept": True, "booking_display": card}
        recovery = {**surface, "confirmation_id": "a"*32}
        with mock.patch.object(admin_voice, "_dispatch_call", new_callable=mock.AsyncMock,
                               return_value={"messages": [], "booking_receipt": receipt}) as relay:
            self.assertEqual(self.client.post(root+"confirm", params=params, headers=stranger, json=confirm).status_code,403)
            self.assertEqual(self.client.post(root+"receipt", params=params, headers=stranger, json=recovery).status_code,403)
            self.assertEqual(self.client.post(root+"receipt", params=params, headers=owner,
                                             json={**recovery,"user_id":self.stranger_id}).status_code,422)
            relay.assert_not_awaited()
            response=self.client.post(root+"confirm",params=params,headers=owner,json=confirm)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()["booking_receipt"],receipt)
            op,payload,key=relay.await_args.args
            self.assertEqual((op,payload["user_id"],payload["business_id"]),("confirm",self.owner_id,self.business_id))
            self.assertEqual(payload["booking_display"],card)
            relay.return_value={"booking_receipt":receipt,"ok":True,"text":"Проверено"}
            response=self.client.post(root+"receipt",params=params,headers=owner,json=recovery)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.headers["cache-control"],"private, no-store")
            self.assertEqual(response.json()["booking_receipt"],receipt)
            self.assertEqual(relay.await_args.args[0],"receipt")
            self.assertEqual(relay.await_args.args[1]["confirmation_id"],"a"*32)
            # Receipt recovery must not depend on the old schedule filter.
            relay.return_value={"booking_receipt":None,"ok":False,"recovery_state":"declined","text":"Отменено"}
            response=self.client.post(root+"receipt",params=params,headers=owner,
                                      json={**recovery,"employee_id":999999,"abandon":True})
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(relay.await_args.args[1]["abandon"])
            self.assertEqual(response.json()["recovery_state"],"declined")
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(Booking)),4)


if __name__ == '__main__':
    unittest.main()
