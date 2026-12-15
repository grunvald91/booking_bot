"""Isolated API database checks; no real push endpoint calls."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import StaticPool
from database.models import Base, User, PushSubscription
from web.api.routes import notifications
from web.api.database import get_db
from web.api.deps import create_token

class PushLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            a = User(telegram_id=101, full_name="A")
            b = User(telegram_id=102, full_name="B")
            db.add_all([a,b])
            await db.flush()
            self.a,self.b = a.id,b.id
            db.add(PushSubscription(user_id=a.id, endpoint="https://fcm.googleapis.com/fcm/send/test",
                                    p256dh="key",auth="secret",is_active=True,binding_scope="account"))
            await db.commit()
        app = FastAPI()
        app.include_router(notifications.router,prefix="/notifications")
        async def db_session():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = db_session
        self.client = TestClient(app)
        self.body = {"endpoint":"https://fcm.googleapis.com/fcm/send/test","keys":{"p256dh":"key","auth":"secret"}}

    async def asyncTearDown(self):
        self.client.close()
        await self.engine.dispose()

    def post(self, path, owner=None, body=None):
        headers = {"Authorization":"Bearer "+create_token(owner)} if owner else {}
        return self.client.post("/notifications/"+path, json=body or self.body, headers=headers)

    def prepare(self, owner, body=None):
        response = self.post("prepare-subscription", owner, body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        return {**(body or self.body), "enrollment_id": response.json()["enrollment_id"]}

    def enroll(self, owner, body=None):
        return self.post("subscribe", owner, self.prepare(owner, body))

    def test_status_is_current_account_and_key_scoped(self):
        a = self.post("subscription-status",self.a)
        self.assertEqual(a.json(),{"enabled":True})
        self.assertIn("no-store",a.headers["cache-control"])
        self.assertEqual(self.post("subscription-status",self.b).json(),{"enabled":False})
        self.assertEqual(self.post("subscription-status").status_code,401)
        self.assertEqual(self.post("subscribe",self.b).status_code,409)
        self.assertEqual(self.post("revoke",body={**self.body,"keys":{"p256dh":"key","auth":"wrong"}}).json(),{"ok":True})
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":True})

    def test_proof_revocation_without_session_and_explicit_rebind(self):
        self.assertEqual(self.post("revoke").json(),{"ok":True})
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":False})
        self.assertEqual(self.post("subscribe",self.b).status_code,409)
        self.assertEqual(self.enroll(self.b).status_code,200)
        self.assertEqual(self.post("subscription-status",self.b).json(),{"enabled":True})
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":False})

    def test_bad_guest_token_cannot_use_authenticated_account_as_fallback(self):
        self.assertEqual(self.post("subscribe",self.a,{**self.body,"notify_token":"not-a-booking"}).status_code,404)


    async def test_unverified_legacy_binding_requires_explicit_reset(self):
        from sqlalchemy import update
        async with self.sessions() as db:
            await db.execute(update(PushSubscription).values(binding_scope="legacy"))
            await db.commit()
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":False})
        self.assertEqual(self.post("subscribe",self.a).status_code,409)
        self.assertEqual(self.post("revoke").json(),{"ok":True})
        self.assertEqual(self.post("subscribe",self.a).status_code,409)
        self.assertEqual(self.enroll(self.a).status_code,200)

    async def test_guest_binding_not_accepted_as_account_binding(self):
        from sqlalchemy import update
        async with self.sessions() as db:
            await db.execute(update(PushSubscription).values(binding_scope="booking:42"))
            await db.commit()
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":False})
        self.assertEqual(self.post("subscribe",self.a).status_code,409)

    def test_outbound_provider_allowlist_and_client_scope(self):
        from types import SimpleNamespace
        from bot.services.push_binding import trusted_push_endpoint, client_scopes
        for url in ["https://fcm.googleapis.com/fcm/send/test",
                    "https://updates.push.services.mozilla.com/wpush/v2/a",
                    "https://web.push.apple.com/a"]:
            self.assertTrue(trusted_push_endpoint(url),url)
        for url in ["http://fcm.googleapis.com/a","https://127.0.0.1/a",
                    "https://fcm.googleapis.com.evil.example/a","https://fcm.googleapis.com@evil.example/a",
                    "https://fcm.googleapis.com:444/a","https://evil.example/a"]:
            self.assertFalse(trusted_push_endpoint(url),url)
            self.assertEqual(self.post("subscribe",self.a,{**self.body,"endpoint":url}).status_code,422)
        self.assertEqual(client_scopes([SimpleNamespace(id=42),SimpleNamespace(id=43)]),
                         {"account","booking:42","booking:43"})


    def test_revoke_invalidates_pending_activation_before_it_arrives(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/new"}
        grant = self.prepare(self.a, fresh)
        self.assertEqual(self.post("subscription-status", self.a, fresh).json(), {"enabled": False})
        self.assertEqual(self.post("revoke", body=fresh).json(), {"ok": True})
        self.assertEqual(self.post("subscribe", self.a, grant).status_code, 409)
        self.assertEqual(self.post("subscription-status", self.a, fresh).json(), {"enabled": False})
        self.assertEqual(self.enroll(self.b, fresh).status_code, 200)
        self.assertEqual(self.post("subscribe", self.a, grant).status_code, 409)
        self.assertEqual(self.post("subscription-status", self.b, fresh).json(), {"enabled": True})

    def test_revocation_before_prepare_never_allows_legacy_activation(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/not-created"}
        self.assertEqual(self.post("revoke", body=fresh).json(), {"ok": True})
        self.assertEqual(self.post("subscribe", self.a, fresh).status_code, 409)
        grant = self.prepare(self.a, fresh)
        self.assertEqual(self.post("subscription-status", self.a, fresh).json(), {"enabled": False})
        self.assertEqual(self.post("subscribe", self.a, fresh).status_code, 409)
        self.assertEqual(self.post("subscribe", self.a, grant).status_code, 200)

    def test_old_grant_cannot_activate_a_new_pending_enrollment(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/rotate"}
        old = self.prepare(self.a, fresh)
        self.assertEqual(self.post("revoke", body=fresh).json(), {"ok": True})
        new = self.prepare(self.a, fresh)
        self.assertNotEqual(old["enrollment_id"], new["enrollment_id"])
        self.assertEqual(self.post("subscribe", self.a, old).status_code, 409)
        self.assertEqual(self.post("subscription-status", self.a, fresh).json(), {"enabled": False})
        self.assertEqual(self.post("subscribe", self.a, new).status_code, 200)

    def test_wrong_keys_cannot_invalidate_pending_enrollment(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/keys"}
        grant = self.prepare(self.a, fresh)
        wrong = {**fresh, "keys": {"p256dh": "key", "auth": "wrong"}}
        self.assertEqual(self.post("revoke", body=wrong).json(), {"ok": True})
        self.assertEqual(self.post("subscribe", self.a, grant).status_code, 200)

    def test_authenticated_delete_invalidates_pending_activation(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/delete"}
        grant = self.prepare(self.a, fresh)
        response = self.client.request("DELETE", "/notifications/subscribe", json=fresh,
            headers={"Authorization": "Bearer " + create_token(self.a)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post("subscribe", self.a, grant).status_code, 409)

    def test_prepare_requires_owner_or_booking_token_and_trusted_provider(self):
        fresh = {**self.body, "endpoint": "https://fcm.googleapis.com/fcm/send/prepare"}
        self.assertEqual(self.post("prepare-subscription", body=fresh).status_code, 401)
        self.assertEqual(self.post("prepare-subscription", self.a, {**fresh, "endpoint": "https://evil.example/"}).status_code, 422)
        self.assertEqual(self.post("prepare-subscription", self.b).status_code, 409)
