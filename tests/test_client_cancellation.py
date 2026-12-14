"""Regression tests for the three authenticated client cancellation entries.

SQLite covers policy, adapters and rollback. Set SERVGO_CANCEL_TEST_DATABASE_URL
to a disposable PostgreSQL database to additionally exercise real row locking.
Each PostgreSQL test uses its own temporary schema, never an existing table.
"""
import asyncio
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from bot.handlers import client as tg
from database import client_cancellation as operation
from database.client_cancellation_policy import CancellationDenial, cancellation_denial
from database.models import (
    Base, Booking, Business, ClientSubscription, Employee, Service,
    Subscription, SubscriptionService, SubscriptionUsage, User,
)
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

        self.committed_deliveries = []
        # Verify the booking commit is visible from the delivery session.
        async def delivery(bookings, db, event, **kwargs):
            self.assertEqual(event, "booking_cancelled")
            saved = await db.get(Booking, bookings[0].id)
            self.assertEqual(saved.status, "cancelled")
            self.assertIsNone(saved.subscription_usage_id)
            self.committed_deliveries.append(saved.id)

        self.dispatch = AsyncMock(side_effect=delivery)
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
                        before = self.dispatch.await_count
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
                        self.assertEqual(self.dispatch.await_count - before, int(allowed))

        foreign, _, _ = await self.make_booking(121, foreign=True)
        before = self.dispatch.await_count
        self.assertEqual((await self.web_cancel(foreign)).status_code, 403)
        self.assertEqual((await self.legacy_cancel(foreign)).status, 403)
        (await self.tg_cancel(foreign)).message.edit_text.assert_not_awaited()
        self.assertEqual((await self.web_cancel(999999)).status_code, 404)
        await self.assert_saved(foreign, "confirmed")
        self.assertEqual(self.dispatch.await_count, before)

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
            before = self.dispatch.await_count
            if channel == "web":
                self.assertEqual((await self.web_cancel(booking_id)).status_code, 200)
            elif channel == "telegram":
                (await self.tg_cancel(booking_id)).message.edit_text.assert_awaited_once()
            else:
                self.assertEqual((await self.legacy_cancel(booking_id)).status, 200)
            await self.assert_saved(booking_id, "cancelled", sub_id, usage_id, version=2)
            self.assertEqual((await self.web_cancel(booking_id)).status_code, 400)
            (await self.tg_cancel(booking_id)).message.edit_text.assert_not_awaited()
            self.assertEqual(self.dispatch.await_count - before, 1)

        late, sub_id, usage_id = await self.make_booking(120, subscription=True)
        before = self.dispatch.await_count
        self.assertEqual((await self.web_cancel(late)).status_code, 400)
        (await self.tg_cancel(late)).message.edit_text.assert_not_awaited()
        await self.assert_saved(late, "confirmed", sub_id, usage_id)
        self.assertEqual(self.dispatch.await_count, before)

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
        self.assertEqual(self.dispatch.await_count, before)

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

    async def test_notification_failure_does_not_break_success(self):
        booking_id, _, _ = await self.make_booking(121)

        async def broken_delivery(bookings, db, event, **kwargs):
            await db.get(Booking, bookings[0].id)
            await db.rollback()
            raise RuntimeError("simulated transport failure")

        self.dispatch.side_effect = broken_delivery
        response = await self.web_cancel(booking_id)
        self.assertEqual(response.status_code, 200, response.text)
        await self.assert_saved(booking_id, "cancelled", version=2)
        self.assertEqual((await self.web_cancel(booking_id)).status_code, 400)
        self.dispatch.assert_awaited_once()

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
        self.dispatch.assert_awaited_once()
        self.assertEqual(self.committed_deliveries, [booking_id])
