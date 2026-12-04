"""Real MCP HTTP transport plus BookingBot's existing SQLite test infrastructure."""
import json
import os
import unittest
from contextlib import asynccontextmanager
from unittest import mock

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from starlette.testclient import TestClient
try:
    import mcp
except ImportError:
    raise unittest.SkipTest('Optional MCP SDK is tested in Booking MCP protocol CI') from None
from web.api import booking_mcp

SIGNING = "m" * 40
STUDIO = "s" * 40


class BookingMCPTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"BOOKING_MCP_SIGNING_KEY": SIGNING,
                                           "STUDIO_INTERNAL_KEY": STUDIO})
        env.start()
        self.addCleanup(env.stop)
        self.scope = booking_mcp.ActorScope(7, 17)
        self.token = booking_mcp.mint_token(self.scope)
        self.headers = {"Authorization": "Bearer " + self.token,
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": "2025-11-25"}
        self.client = TestClient(booking_mcp.create_app(), base_url="http://127.0.0.1:8091")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.db = mock.AsyncMock()
        self.db.get.return_value = mock.Mock(is_active=True)

        @asynccontextmanager
        async def session():
            yield self.db

        dbpatch = mock.patch.object(booking_mcp, "async_session", session)
        dbpatch.start()
        self.addCleanup(dbpatch.stop)
        role = mock.patch.object(booking_mcp.studio_schedule, "studio_role", new_callable=mock.AsyncMock,
                                 side_effect=lambda db, uid, bid: "administrator" if (uid,bid)==(7,17) else None)
        self.role = role.start()
        self.addCleanup(role.stop)

    def request(self, method, params=None, headers=None, rid=1):
        return self.client.post("/mcp", headers=self.headers if headers is None else headers,
            json={"jsonrpc":"2.0", "id":rid, "method":method, "params":params or {}})

    def initialize(self):
        response = self.request("initialize", {"protocolVersion":"2025-11-25","capabilities":{},
                                               "clientInfo":{"name":"servgo-test","version":"1"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("result", response.json())
        self.client.post("/mcp", headers=self.headers,
                         json={"jsonrpc":"2.0","method":"notifications/initialized"})

    def test_authentication_and_origin(self):
        self.assertEqual(self.request("tools/list", headers={"Accept":"application/json"}).status_code,401)
        self.assertEqual(self.request("tools/list", headers={**self.headers,"Authorization":"Bearer invalid"}).status_code,401)
        self.assertEqual(self.request("tools/list", headers={**self.headers,"Origin":"https://example.test"}).status_code,403)
        with mock.patch.dict(os.environ, {"BOOKING_MCP_SIGNING_KEY":""}):
            self.assertEqual(self.request("tools/list").status_code,503)

    def test_catalogue_and_tenant_scope(self):
        self.initialize()
        response = self.request("tools/list")
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"private, no-store")
        tools = response.json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},{"booking_options","find_contacts","list_bookings"})
        for tool in tools:
            self.assertNotIn("business_id",tool["inputSchema"]["properties"])
            self.assertNotIn("user_id",tool["inputSchema"]["properties"])
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertIn("outputSchema",tool)

        payload = {"business_id":17,"today":"2026-12-04","timezone":"Europe/Moscow",
                   "day":None,"service_id":None,"services":[],"resources":[],"slots":[],
                   "prepayment_enabled":False,"business_type":"salon"}
        from starlette.responses import JSONResponse
        with mock.patch.object(booking_mcp.studio_schedule,"studio_booking_options",
                               new_callable=mock.AsyncMock,return_value=JSONResponse(payload)) as read:
            reply = self.request("tools/call",{"name":"booking_options","arguments":{}}).json()["result"]
            self.assertFalse(reply.get("isError",False),reply)
            self.assertEqual(reply["structuredContent"],payload)
            self.assertEqual(read.await_args.kwargs["business_id"],17)
            self.assertEqual(read.await_args.kwargs["user_id"],7)
            read.reset_mock()
            denied = self.request("tools/call",{"name":"booking_options","arguments":{"business_id":19}}).json()
            self.assertTrue("error" in denied or denied["result"]["isError"],denied)
            read.assert_not_awaited()
            foreign = booking_mcp.mint_token(booking_mcp.ActorScope(7,19))
            denied = self.request("tools/call",{"name":"booking_options","arguments":{}},
                headers={**self.headers,"Authorization":"Bearer "+foreign}).json()
            self.assertTrue("error" in denied or denied["result"]["isError"],denied)
            read.assert_not_awaited()
            self.role.side_effect = lambda *a: None
            denied = self.request("tools/call",{"name":"booking_options","arguments":{}}).json()
            self.assertTrue("error" in denied or denied["result"]["isError"],denied)
            read.assert_not_awaited()

    def test_private_phone_and_mutation_never_reach_handlers(self):
        self.initialize()
        with mock.patch.object(booking_mcp.studio_schedule,"studio_booking_contacts",new_callable=mock.AsyncMock) as read, \
             mock.patch.object(booking_mcp.studio_schedule,"studio_booking_confirm",new_callable=mock.AsyncMock) as write:
            denied = self.request("tools/call",{"name":"find_contacts","arguments":{"q":"+79990000001"}}).json()
            self.assertTrue("error" in denied or denied["result"]["isError"],denied)
            denied = self.request("tools/call",{"name":"confirm_booking","arguments":{}}).json()
            self.assertTrue("error" in denied or denied["result"]["isError"],denied)
            read.assert_not_awaited()
            write.assert_not_awaited()

    def test_result_validation_and_revocation_during_read(self):
        self.initialize()
        from starlette.responses import JSONResponse
        payload = {"business_id":17,"page":1,"has_more":False,"contacts":[{
            "key":"m:3","name":"Марина","phone_hint":"•••• 1234","has_phone":True,"stage":"new"}]}
        with mock.patch.object(booking_mcp.studio_schedule,"studio_booking_contacts",
                               new_callable=mock.AsyncMock,return_value=JSONResponse(payload)) as read:
            reply = self.request("tools/call",{"name":"find_contacts","arguments":{"q":"1234"}}).json()["result"]
            self.assertEqual(reply["structuredContent"],payload)
            read.return_value = JSONResponse({**payload,"business_id":19})
            reply = self.request("tools/call",{"name":"find_contacts","arguments":{"q":"1234"}}).json()["result"]
            self.assertTrue(reply["isError"])
            self.assertNotIn("Марина",json.dumps(reply,ensure_ascii=False))
            read.return_value = JSONResponse(payload)
            self.role.side_effect = ["administrator",None]
            reply = self.request("tools/call",{"name":"find_contacts","arguments":{"q":"1234"}}).json()["result"]
            self.assertTrue(reply["isError"])
            self.assertNotIn("Марина",json.dumps(reply,ensure_ascii=False))

    def test_token_is_scoped_and_expires(self):
        with mock.patch.object(booking_mcp.time,"time",return_value=100):
            token = booking_mcp.mint_token(self.scope,ttl=1)
        self.assertEqual(self.request("tools/list",headers={**self.headers,"Authorization":"Bearer "+token}).status_code,401)
        with self.assertRaises(ValueError):
            booking_mcp.mint_token(self.scope,ttl=121)


if __name__ == "__main__":
    unittest.main()
