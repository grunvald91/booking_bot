"""Regression tests for the three authenticated client cancellation entries.

SQLite covers policy, adapters and rollback. Set SERVGO_CANCEL_TEST_DATABASE_URL
to a disposable PostgreSQL database to additionally exercise real row locking.
Each PostgreSQL test uses its own temporary schema, never an existing table.
"""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from bot.handlers import client as tg
from database import client_cancellation as operation
from database.client_cancellation_policy import CancellationDenial, cancellation_denial
from database.models import (
    Base, Booking, Business, ClientSubscription, Employee, Service,
    Subscription, SubscriptionService, SubscriptionUsage, User, PushSubscription,
)
from database.client_cancellation_outbox import CancellationEvent, CancellationDelivery
from bot.services import cancellation_notification_worker as worker
from bot.services.cancellation_notification_plan import enqueue_cancellation
from web.api.database import get_db
from web.api.deps import get_current_user
from web.api.routes import client as web
from webapp import server as legacy

NOW = datetime(2030, 1, 7, 10, 0)
PG_URL = os.getenv("SERVGO_CANCEL_TEST_DATABASE_URL")


class MockClock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


class CancellationPolicyTest(unittest.TestCase):
    def test_strict_boundary_and_statuses(self):
        for status in ("pending", "confirmed", "completed", "cancelled",
                       "pending_prepayment", "prepayment_sent", "prepayment_confirmed"):
            for minutes in (121, 120, 119, 0, -1):
                with self.subTest(status=status, minutes=minutes):
                    start = NOW + timedelta(minutes=minutes)
                    booking = SimpleNamespace(client_id=7, status=status,
                                              booking_date=start.date(), booking_time=start.time())
                    expected = status in ("pending", "confirmed") and minutes > 120
                    self.assertEqual(cancellation_denial(booking, 7, NOW) is None, expected)
                    self.assertEqual(cancellation_denial(booking, 8, NOW),
                                     CancellationDenial.NOT_OWNER)


class ClientCancellationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if PG_URL:
            self.schema = "cancel_test_" + uuid4().hex
            self.admin_engine = create_async_engine(PG_URL)
            async with self.admin_engine.begin() as conn:
                await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
            self.engine = create_async_engine(
                PG_URL, connect_args={"server_settings": {"search_path": self.schema}}
            )
        else:
            self.engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            owner = User(telegram_id=101, full_name="Owner")
            customer = User(telegram_id=102, full_name="Customer")
            stranger = User(telegram_id=103, full_name="Stranger")
            db.add_all([owner, customer, stranger])
            await db.flush()
            biz = Business(owner_id=owner.id, name="Salon", business_type="beauty")
            db.add(biz)
            await db.flush()
            service = Service(business_id=biz.id, name="Cut", duration_minutes=30, price=500)
            employee = Employee(business_id=biz.id, name="Master", is_active=True)
            plan = Subscription(business_id=biz.id, name="Plan", price=500, validity_days=30)
            db.add_all([service, employee, plan])
            await db.flush()
            db.add(SubscriptionService(subscription_id=plan.id, service_id=service.id, quantity=1))
            self.customer_id, self.stranger_id = customer.id, stranger.id
            self.owner_id = owner.id
            self.biz_id, self.service_id, self.employee_id, self.plan_id = (
                biz.id, service.id, employee.id, plan.id
            )
            await db.commit()

        app = FastAPI()
        app.include_router(web.router)

        async def db_dep():
            async with self.sessions() as db:
                yield db

        async def user_dep():
            return SimpleNamespace(id=self.customer_id)

        app.dependency_overrides[get_db] = db_dep
        app.dependency_overrides[get_current_user] = user_dep
        self.http = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.http.aclose)

        self.dispatch = AsyncMock(side_effect=AssertionError("Immediate notification is forbidden"))
        for target, value in (
            ("database.client_cancellation.local_now", lambda: NOW),
            ("web.api.routes.client.local_now", lambda: NOW),
            ("bot.handlers.client.local_now", lambda: NOW),
            ("webapp.server.local_now", lambda: NOW),
            ("bot.handlers.client.async_session_maker", self.sessions),
            ("webapp.server.async_session_maker", self.sessions),
            ("bot.services.notification_events.dispatch_booking_event", self.dispatch),
            ("bot.handlers.client.get_user_roles", AsyncMock(return_value=(False, False))),
            ("webapp.server.get_authenticated_telegram_user", AsyncMock(return_value={"id": 102})),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        await self.engine.dispose()
        if PG_URL:
            async with self.admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
            await self.admin_engine.dispose()

    async def make_booking(self, minutes, status="confirmed", *, foreign=False, subscription=False, **extra):
        start = NOW + timedelta(minutes=minutes)
        async with self.sessions() as db:
            booking = Booking(
                business_id=self.biz_id, service_id=self.service_id, employee_id=self.employee_id,
                client_id=self.stranger_id if foreign else self.customer_id,
                booking_date=start.date(), booking_time=start.time(), status=status, **extra
            )
            db.add(booking)
            await db.flush()
            sub_id = usage_id = None
            if subscription:
                sub = ClientSubscription(
                    subscription_id=self.plan_id, business_id=self.biz_id,
                    client_id=booking.client_id, expires_at=NOW + timedelta(days=30),
                    status="depleted",
                )
                db.add(sub)
                await db.flush()
                usage = SubscriptionUsage(
                    client_subscription_id=sub.id, service_id=self.service_id, booking_id=booking.id,
                )
                db.add(usage)
                await db.flush()
                booking.subscription_usage_id = usage.id
                sub_id, usage_id = sub.id, usage.id
            await db.commit()
            return booking.id, sub_id, usage_id

    async def tg_cancel(self, booking_id, telegram_id=102):
        callback = SimpleNamespace(
            data=f"cancel_booking:{booking_id}",
            from_user=SimpleNamespace(id=telegram_id, username=None, full_name="Customer"),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
            answer=AsyncMock(),
        )
        await tg.cancel_booking_by_client(callback)
        return callback

    async def web_cancel(self, booking_id):
        return await self.http.post(f"/bookings/{booking_id}/cancel")

    async def legacy_cancel(self, booking_id):
        return await legacy.api_client_cancel_booking(
            SimpleNamespace(match_info={"booking_id": str(booking_id)})
        )

    async def event_count(self):
        async with self.sessions() as db:
            return await db.scalar(select(func.count()).select_from(CancellationEvent))

    async def deliveries(self, booking_id):
        async with self.sessions() as db:
            return list((await db.scalars(select(CancellationDelivery)
                .join(CancellationEvent, CancellationDelivery.event_id == CancellationEvent.id)
                .where(CancellationEvent.booking_id == booking_id)
                .order_by(CancellationDelivery.id))).all())

    async def add_push(self, user_id, scope, endpoint):
        async with self.sessions() as db:
            sub = PushSubscription(user_id=user_id, binding_scope=scope, endpoint=endpoint,
                                   p256dh="test-key", auth="test-auth", is_active=True)
            db.add(sub)
            await db.flush()
            sub_id = sub.id
            await db.commit()
            return sub_id

    async def assert_saved(self, booking_id, status, sub_id=None, usage_id=None, *, version=1):
        async with self.sessions() as db:
            booking = await db.get(Booking, booking_id)
            self.assertEqual(booking.status, status)
            self.assertEqual(booking.version, version)
            if sub_id is not None:
                sub = await db.get(ClientSubscription, sub_id)
                usage = await db.get(SubscriptionUsage, usage_id)
                if status == "cancelled":
                    self.assertEqual(sub.status, "active")
                    self.assertIsNone(usage)
                    self.assertIsNone(booking.subscription_usage_id)
                else:
                    self.assertEqual(sub.status, "depleted")
                    self.assertIsNotNone(usage)
                    self.assertEqual(booking.subscription_usage_id, usage_id)

    async def test_boundary_and_ownership_all_entries(self):
        for status in ("pending", "confirmed", "completed", "cancelled",
                       "pending_prepayment", "prepayment_sent", "prepayment_confirmed"):
            for minutes in (121, 120, 119, 0, -1):
                allowed = status in ("pending", "confirmed") and minutes > 120
                for channel in ("web", "telegram", "legacy"):
                    with self.subTest(channel=channel, minutes=minutes, status=status):
                        booking_id, _, _ = await self.make_booking(minutes, status)
                        before = await self.event_count()
                        if channel == "web":
                            result = await self.web_cancel(booking_id)
                            self.assertEqual(result.status_code, 200 if allowed else 400, result.text)
                        elif channel == "telegram":
                            result = await self.tg_cancel(booking_id)
                            self.assertEqual(result.message.edit_text.await_count, int(allowed))
                            if not allowed:
                                self.assertTrue(result.answer.await_args.kwargs["show_alert"])
                        else:
                            result = await self.legacy_cancel(booking_id)
                            self.assertEqual(result.status, 200 if allowed else 400)
                        await self.assert_saved(booking_id, "cancelled" if allowed else status,
                                                version=2 if allowed else 1)
                        self.assertEqual((await self.event_count()) - before, int(allowed))

        foreign, _, _ = await self.make_booking(121, foreign=True)
        before = await self.event_count()
        self.assertEqual((await self.web_cancel(foreign)).status_code, 403)
        self.assertEqual((await self.legacy_cancel(foreign)).status, 403)
        (await self.tg_cancel(foreign)).message.edit_text.assert_not_awaited()
        self.assertEqual((await self.web_cancel(999999)).status_code, 404)
        await self.assert_saved(foreign, "confirmed")
        self.assertEqual(await self.event_count(), before)

    async def test_web_and_both_telegram_lists_hide_expired_button(self):
        allowed = (await self.make_booking(121, "pending"))[0]
        boundary = (await self.make_booking(120))[0]
        late = (await self.make_booking(119))[0]
        prepay = (await self.make_booking(180, "prepayment_sent"))[0]
        resp = await self.http.get("/my/bookings")
        self.assertEqual(resp.status_code, 200, resp.text)
        flags = {item["id"]: item["can_cancel"] for item in resp.json()}
        self.assertEqual(flags, {allowed: True, boundary: False, late: False, prepay: False})
        user = SimpleNamespace(id=102, username=None, full_name="Customer")
        message = SimpleNamespace(from_user=user, answer=AsyncMock())
        callback = SimpleNamespace(from_user=user, message=SimpleNamespace(answer=AsyncMock()),
                                   answer=AsyncMock())
        await tg.show_my_bookings(message)
        await tg.back_to_bookings_handler(callback)
        for sender in (message.answer, callback.message.answer):
            markup = sender.await_args.kwargs["reply_markup"]
            callbacks = {btn.callback_data for row in markup.inline_keyboard for btn in row}
            self.assertIn(f"cancel_booking:{allowed}", callbacks)
            for denied in (boundary, late, prepay):
                self.assertNotIn(f"cancel_booking:{denied}", callbacks)
        # A stale allowed button becomes invalid at exactly two hours.
        with patch("database.client_cancellation.local_now", lambda: NOW + timedelta(minutes=1)):
            (await self.tg_cancel(allowed)).message.edit_text.assert_not_awaited()
        await self.assert_saved(allowed, "pending")
        self.dispatch.assert_not_awaited()

    async def test_subscription_return_once_and_rollback(self):
        for channel in ("web", "telegram", "legacy"):
            booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
            before = await self.event_count()
            if channel == "web":
                self.assertEqual((await self.web_cancel(booking_id)).status_code, 200)
            elif channel == "telegram":
                (await self.tg_cancel(booking_id)).message.edit_text.assert_awaited_once()
            else:
                self.assertEqual((await self.legacy_cancel(booking_id)).status, 200)
            await self.assert_saved(booking_id, "cancelled", sub_id, usage_id, version=2)
            self.assertEqual((await self.web_cancel(booking_id)).status_code, 400)
            (await self.tg_cancel(booking_id)).message.edit_text.assert_not_awaited()
            self.assertEqual((await self.event_count()) - before, 1)

        late, sub_id, usage_id = await self.make_booking(120, subscription=True)
        before = await self.event_count()
        self.assertEqual((await self.web_cancel(late)).status_code, 400)
        (await self.tg_cancel(late)).message.edit_text.assert_not_awaited()
        await self.assert_saved(late, "confirmed", sub_id, usage_id)
        self.assertEqual(await self.event_count(), before)

        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        real_release = operation.release_subscription_usage

        async def fail_after_release(*args, **kwargs):
            await real_release(*args, **kwargs)
            raise RuntimeError("simulated failure before commit")

        with patch.object(operation, "release_subscription_usage", fail_after_release):
            async with self.sessions() as db:
                with self.assertRaises(RuntimeError):
                    await operation.cancel_client_booking(db, booking_id, self.customer_id)
        await self.assert_saved(booking_id, "confirmed", sub_id, usage_id)
        self.assertEqual(await self.event_count(), before)

    async def test_paid_confirmed_and_multi_service_visit_unchanged(self):
        first, _, _ = await self.make_booking(
            121, prepayment_amount=100, prepayment_confirmed_at=NOW - timedelta(days=1)
        )
        sibling, _, _ = await self.make_booking(151)
        self.assertEqual((await self.web_cancel(first)).status_code, 200)
        await self.assert_saved(sibling, "confirmed")
        async with self.sessions() as db:
            paid = await db.get(Booking, first)
            self.assertEqual(paid.prepayment_amount, 100)
            self.assertEqual(paid.prepayment_confirmed_at, NOW - timedelta(days=1))

    async def test_queue_persists_without_transport_and_retries_only_failed_channel(self):
        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        push_id = await self.add_push(self.customer_id, "account", "https://fcm.googleapis.com/fcm/send/customer")
        await self.add_push(self.customer_id, "legacy", "https://fcm.googleapis.com/fcm/send/legacy")
        await self.add_push(self.stranger_id, "account", "https://fcm.googleapis.com/fcm/send/stranger")
        response = await self.web_cancel(booking_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.dispatch.assert_not_awaited()
        await self.assert_saved(booking_id, "cancelled", sub_id, usage_id, version=2)
        self.assertEqual(await self.event_count(), 1)
        jobs = await self.deliveries(booking_id)
        self.assertEqual({(j.audience, j.channel, j.recipient_id) for j in jobs},
                         {("staff", "telegram", 101), ("client", "telegram", 102),
                          ("client", "webpush", push_id)})
        self.assertTrue(all(j.state == "pending" and j.attempts == 0 for j in jobs))

        # New worker/session after the request has completely finished.
        calls = []
        async def transport(job, db):
            calls.append(job.id)
            if job.channel == "webpush" and job.attempts == 1:
                return worker.Result("retry", "http_503")
            return worker.Result("delivered")

        await worker.drain(self.sessions, transport=transport)
        jobs = await self.deliveries(booking_id)
        push = next(j for j in jobs if j.channel == "webpush")
        self.assertEqual(push.state, "pending")
        self.assertEqual(push.attempts, 1)
        self.assertTrue(all(j.state == "delivered" for j in jobs if j.channel == "telegram"))
        self.assertGreater(push.next_attempt_at, worker.utc_now())
        await worker.drain(self.sessions, transport=transport)
        self.assertEqual(len(calls), 3)
        async with self.sessions() as db:
            row = await db.get(CancellationDelivery, push.id)
            row.next_attempt_at = worker.utc_now() - timedelta(seconds=1)
            await db.commit()
        await worker.drain(self.sessions, transport=transport)
        self.assertEqual(calls.count(push.id), 2)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(j.state == "delivered" for j in await self.deliveries(booking_id)))
        self.assertTrue(all(j.payload == {} for j in await self.deliveries(booking_id)))

    async def test_enqueue_failure_rolls_back_cancellation_subscription_and_event(self):
        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        async def fail(db, booking, **kwargs):
            await enqueue_cancellation(db, booking, **kwargs)
            raise RuntimeError("outbox insert failure")
        with patch.object(operation, "enqueue_cancellation", fail):
            async with self.sessions() as db:
                with self.assertRaises(RuntimeError):
                    await operation.cancel_client_booking(db, booking_id, self.customer_id)
        await self.assert_saved(booking_id, "confirmed", sub_id, usage_id)
        self.assertEqual(await self.event_count(), 0)
        self.assertEqual(await self.deliveries(booking_id), [])

    async def test_telegram_does_not_send_second_client_message_and_expired_lease_recovers(self):
        booking_id, _, _ = await self.make_booking(121)
        await self.tg_cancel(booking_id)
        jobs = await self.deliveries(booking_id)
        self.assertEqual([(j.audience, j.channel, j.recipient_id) for j in jobs],
                         [("staff", "telegram", 101)])
        job_id, old_token = await worker.claim(self.sessions)
        # Simulate hard stop after durable claim and before transport.
        async with self.sessions() as db:
            row = await db.get(CancellationDelivery, job_id)
            self.assertEqual(row.attempts, 0)
            row.next_attempt_at = worker.utc_now() - timedelta(seconds=1)
            await db.commit()
        new_id, new_token = await worker.claim(self.sessions)
        self.assertEqual(new_id, job_id)
        self.assertNotEqual(new_token, old_token)
        transport = AsyncMock(return_value=worker.Result("delivered"))
        await worker.deliver(self.sessions, job_id, old_token, transport=transport)
        transport.assert_not_awaited()
        await worker.deliver(self.sessions, job_id, new_token, transport=transport)
        transport.assert_awaited_once()
        job = (await self.deliveries(booking_id))[0]
        self.assertEqual((job.state, job.attempts), ("delivered", 1))

    async def test_crash_after_attempt_start_recovers_with_new_token(self):
        booking_id, _, _ = await self.make_booking(121)
        await self.tg_cancel(booking_id)
        job_id, token = await worker.claim(self.sessions)
        self.assertTrue(await worker.begin_attempt(self.sessions, job_id, token))
        async with self.sessions() as db:
            row = await db.get(CancellationDelivery, job_id)
            self.assertEqual((row.state, row.attempts), ("sending", 1))
            row.next_attempt_at = worker.utc_now() - timedelta(seconds=1)
            await db.commit()
        new_id, new_token = await worker.claim(self.sessions)
        self.assertEqual(new_id, job_id)
        transport = AsyncMock(return_value=worker.Result("delivered"))
        await worker.deliver(self.sessions, job_id, token, transport=transport)
        transport.assert_not_awaited()
        await worker.deliver(self.sessions, job_id, new_token, transport=transport)
        self.assertEqual(transport.await_count, 1)
        job = (await self.deliveries(booking_id))[0]
        self.assertEqual((job.state, job.attempts), ("delivered", 2))

    @unittest.skipUnless(PG_URL, "requires independent PostgreSQL worker locks")
    async def test_parallel_workers_do_not_resend_a_claimed_delivery(self):
        booking_id, _, _ = await self.make_booking(121)
        await self.tg_cancel(booking_id)
        started, release = asyncio.Event(), asyncio.Event()
        async def transport(job, db):
            started.set()
            await release.wait()
            return worker.Result("delivered")
        first = asyncio.create_task(worker.drain(self.sessions, transport=transport))
        try:
            await asyncio.wait_for(started.wait(), 5)
            second = AsyncMock(return_value=worker.Result("delivered"))
            await asyncio.wait_for(worker.drain(self.sessions, transport=second), 5)
            second.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(first, 5)
        job = (await self.deliveries(booking_id))[0]
        self.assertEqual((job.state, job.attempts), ("delivered", 1))

    async def test_push_staff_and_client_scopes_and_routes(self):
        booking_id, _, _ = await self.make_booking(121)
        owner = await self.add_push(self.owner_id, "account", "https://fcm.googleapis.com/fcm/send/owner")
        client = await self.add_push(self.customer_id, f"booking:{booking_id}",
                                     "https://fcm.googleapis.com/fcm/send/clientbooking")
        await self.add_push(self.customer_id, f"booking:{booking_id+100}",
                            "https://fcm.googleapis.com/fcm/send/otherbooking")
        await self.tg_cancel(booking_id)
        jobs = await self.deliveries(booking_id)
        self.assertEqual({(j.audience, j.channel, j.recipient_id) for j in jobs},
                         {("staff", "telegram", 101), ("staff", "webpush", owner),
                          ("client", "webpush", client)})
        from bot.services.push_routes import staff_push_url
        staff = next(j for j in jobs if j.recipient_id == owner and j.channel == "webpush")
        expected = staff_push_url(business_id=self.biz_id, booking_id=booking_id,
                                  booking_date=(NOW + timedelta(minutes=121)).date(), owner=True, payment=False)
        self.assertEqual(staff.payload["notification"]["url"], expected)
        customer = next(j for j in jobs if j.recipient_id == client and j.channel == "webpush")
        self.assertEqual(customer.payload["notification"]["url"], "/my")

    async def test_timeout_unknown_retries_and_exhaustion_is_terminal(self):
        booking_id, _, _ = await self.make_booking(121)
        await self.tg_cancel(booking_id)
        # Provider may accept the first message before its response is lost.
        # Retry is intentionally at-least-once, not exactly-once.
        transport = AsyncMock(return_value=worker.Result("retry", "telegram_timeout_unknown"))
        for _ in range(worker.MAX_ATTEMPTS):
            await worker.drain(self.sessions, transport=transport)
            job = (await self.deliveries(booking_id))[0]
            if job.state == "pending":
                async with self.sessions() as db:
                    row = await db.get(CancellationDelivery, job.id)
                    row.next_attempt_at = worker.utc_now() - timedelta(seconds=1)
                    await db.commit()
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.last_error, "telegram_timeout_unknown")
        self.assertEqual(job.attempts, worker.MAX_ATTEMPTS)
        self.assertEqual(job.payload, {})
        await worker.drain(self.sessions, transport=transport)
        self.assertEqual(transport.await_count, worker.MAX_ATTEMPTS)

    async def test_rebound_push_is_not_sent(self):
        booking_id, _, _ = await self.make_booking(121)
        push_id = await self.add_push(self.customer_id, "account", "https://fcm.googleapis.com/fcm/send/rebound")
        await self.web_cancel(booking_id)
        async with self.sessions() as db:
            sub = await db.get(PushSubscription, push_id)
            sub.user_id = self.stranger_id
            await db.commit()
        with patch.object(worker, "send_telegram", AsyncMock(return_value=worker.Result("delivered"))), \
             patch.object(worker, "webpush_async", AsyncMock()) as push:
            await worker.drain(self.sessions)
            push.assert_not_awaited()
        job = next(j for j in await self.deliveries(booking_id) if j.channel == "webpush")
        self.assertEqual((job.state, job.last_error), ("failed", "push_subscription_changed"))

    @unittest.skipUnless(PG_URL, "requires independent process with PostgreSQL")
    async def test_process_exit_after_commit_then_worker_restart(self):
        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        source = """
import asyncio, os, sys
from datetime import datetime
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from database import client_cancellation as operation
async def main():
    engine = create_async_engine(os.environ["SERVGO_CANCEL_TEST_DATABASE_URL"],
        connect_args={"server_settings": {"search_path": sys.argv[1]}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    operation.local_now = lambda: datetime(2030, 1, 7, 10)
    async with sessions() as db:
        await operation.cancel_client_booking(db, int(sys.argv[2]), int(sys.argv[3]))
        os._exit(0)
asyncio.run(main())
"""
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", source,
            self.schema, str(booking_id), str(self.customer_id))
        self.assertEqual(await asyncio.wait_for(process.wait(), 30), 0)
        await self.assert_saved(booking_id, "cancelled", sub_id, usage_id, version=2)
        self.assertEqual(await self.event_count(), 1)
        transport = AsyncMock(return_value=worker.Result("delivered"))
        await worker.drain(self.sessions, transport=transport)
        self.assertEqual(transport.await_count, 2)
        self.assertTrue(all(j.state == "delivered" for j in await self.deliveries(booking_id)))

    @unittest.skipUnless(PG_URL, "requires real PostgreSQL row locks")
    async def test_deadline_is_rechecked_after_waiting_for_row_lock(self):
        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        clock = MockClock(NOW)
        with patch("database.client_cancellation.local_now", clock.now):
            async with self.sessions() as blocker:
                await blocker.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
                task = asyncio.create_task(self.web_cancel(booking_id))
                await asyncio.sleep(0.1)
                self.assertFalse(task.done())
                clock.value = NOW + timedelta(minutes=1)
                await blocker.commit()
            response = await asyncio.wait_for(task, timeout=15)
        self.assertEqual(response.status_code, 400, response.text)
        await self.assert_saved(booking_id, "confirmed", sub_id, usage_id)
        self.dispatch.assert_not_awaited()

    async def test_preloaded_booking_is_refreshed_before_mutation(self):
        booking_id, _, _ = await self.make_booking(121)
        async with self.sessions() as stale:
            old_booking = await stale.get(Booking, booking_id)
            async with self.sessions() as other:
                current = await other.get(Booking, booking_id)
                current.status = "completed"
                await other.commit()
            self.assertEqual(old_booking.status, "confirmed")
            with self.assertRaises(operation.ClientCancellationError) as error:
                await operation.cancel_client_booking(stale, booking_id, self.customer_id)
            self.assertEqual(error.exception.reason, CancellationDenial.INVALID_STATUS)
        await self.assert_saved(booking_id, "completed")
        self.dispatch.assert_not_awaited()

    @unittest.skipUnless(PG_URL, "requires real PostgreSQL row locks")
    async def test_concurrent_web_and_telegram_only_one_winner(self):
        booking_id, sub_id, usage_id = await self.make_booking(121, subscription=True)
        async with self.sessions() as blocker:
            await blocker.execute(select(Booking).where(Booking.id == booking_id).with_for_update())
            web_task = asyncio.create_task(self.web_cancel(booking_id))
            tg_task = asyncio.create_task(self.tg_cancel(booking_id))
            await asyncio.sleep(0.1)
            self.assertFalse(web_task.done())
            self.assertFalse(tg_task.done())
            await blocker.commit()
        response, callback = await asyncio.wait_for(asyncio.gather(web_task, tg_task), timeout=15)
        self.assertIn(response.status_code, (200, 400))
        self.assertEqual(int(response.status_code == 200) + callback.message.edit_text.await_count, 1)
        await self.assert_saved(booking_id, "cancelled", sub_id, usage_id, version=2)
        self.dispatch.assert_not_awaited()
        self.assertEqual(await self.event_count(), 1)
        self.assertIn(len(await self.deliveries(booking_id)), (1, 2))
