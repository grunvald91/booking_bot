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
            db.add(PushSubscription(user_id=a.id, endpoint="https://push.example/device",
                                    p256dh="key",auth="secret",is_active=True))
            await db.commit()
        app = FastAPI()
        app.include_router(notifications.router,prefix="/notifications")
        async def db_session():
            async with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = db_session
        self.client = TestClient(app)
        self.body = {"endpoint":"https://push.example/device","keys":{"p256dh":"key","auth":"secret"}}

    async def asyncTearDown(self):
        self.client.close()
        await self.engine.dispose()

    def post(self, path, owner=None, body=None):
        headers = {"Authorization":"Bearer "+create_token(owner)} if owner else {}
        return self.client.post("/notifications/"+path, json=body or self.body, headers=headers)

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
        self.assertEqual(self.post("subscribe",self.b).status_code,200)
        self.assertEqual(self.post("subscription-status",self.b).json(),{"enabled":True})
        self.assertEqual(self.post("subscription-status",self.a).json(),{"enabled":False})

    def test_bad_guest_token_cannot_use_authenticated_account_as_fallback(self):
        self.assertEqual(self.post("subscribe",self.a,{**self.body,"notify_token":"not-a-booking"}).status_code,404)
