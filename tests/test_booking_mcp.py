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
from web.api.booking_mcp_preview import resolve_preview
from cryptography.fernet import Fernet

SIGNING = "m" * 40
STUDIO = "s" * 40


class BookingMCPTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"BOOKING_MCP_SIGNING_KEY": SIGNING,
                                           "STUDIO_INTERNAL_KEY": STUDIO,
                                           "BOOKING_MCP_APPROVAL_KEY": "a" * 40,
                                           "BOOKING_MCP_PREVIEW_KEY": Fernet.generate_key().decode()})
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
        self.assertEqual({t["name"] for t in tools},{"booking_options","find_contacts","list_bookings",
                         "prepare_booking","prepare_reschedule","prepare_cancellation","prepare_service_change"})
        for tool in tools:
            self.assertNotIn("business_id",tool["inputSchema"]["properties"])
            self.assertNotIn("user_id",tool["inputSchema"]["properties"])
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertIn("outputSchema",tool)
            if tool["name"].startswith("prepare_"):
                self.assertNotIn("fingerprint",tool["outputSchema"]["properties"])
                self.assertIn("operation_ref",tool["outputSchema"]["properties"])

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

    def test_prepare_booking_seals_exact_selection_and_never_commits(self):
        self.initialize()
        from starlette.responses import JSONResponse
        from fastapi import HTTPException
        import time
        choice = {"contact_key":"m:3","service_id":4,"resource_id":5,
                  "day":"2026-12-05","time":"12:00"}
        preview = {**choice,"business_id":17,"business_name":"Салон",
                   "client_name":"Марина","phone_hint":"•••• 1234",
                   "service_name":"Стрижка","resource_name":"Алексей",
                   "duration_minutes":60,"price":1500,"timezone":"Europe/Moscow",
                   "expires_at":int(time.time())+600,"fingerprint":"f"*64}
        with mock.patch.object(booking_mcp.studio_schedule,"studio_booking_preview",
                               new_callable=mock.AsyncMock,return_value=JSONResponse(preview)) as prepare, \
             mock.patch.object(booking_mcp.studio_schedule,"studio_booking_confirm",new_callable=mock.AsyncMock) as write:
            result = self.request("tools/call",{"name":"prepare_booking","arguments":choice}).json()["result"]
            self.assertFalse(result.get("isError",False),result)
            public = result["structuredContent"]
            self.assertNotIn("fingerprint",public)
            self.assertNotIn("f"*64,json.dumps(result))
            reference = public["operation_ref"]
            op, commit = resolve_preview(reference,7,17)
            self.assertEqual(op.name,"confirm_booking")
            self.assertEqual(commit.model_dump(mode="json",exclude={"request_id","fingerprint","expires_at"}),choice)
            self.assertEqual(commit.fingerprint,"f"*64)
            self.assertEqual(resolve_preview(reference,7,17)[1].request_id,commit.request_id)
            for actor,business in ((8,17),(7,18)):
                with self.assertRaises(HTTPException):
                    resolve_preview(reference,actor,business)
            with self.assertRaises(HTTPException):
                resolve_preview("x"+reference,7,17)
            self.assertEqual(prepare.await_args.kwargs["body"].model_dump(mode="json"),choice)
            self.assertEqual(prepare.await_args.kwargs["business_id"],17)
            prepare.return_value = JSONResponse({**preview,"time":"13:00"})
            invalid = self.request("tools/call",{"name":"prepare_booking","arguments":choice}).json()["result"]
            self.assertTrue(invalid["isError"])
            write.assert_not_awaited()

    def test_other_prepare_operations_preserve_exact_payload(self):
        from web.api.booking_mcp_preview import seal_preview
        from fastapi import HTTPException
        import time
        visit = {"booking_id":9,"client_name":"Марина","service_id":4,"service_name":"Стрижка",
                 "resource_id":5,"resource_name":"Алексей","day":"2026-12-05","time":"12:00",
                 "duration_minutes":60,"status":"confirmed","version":1}
        base = {"business_id":17,"timezone":"Europe/Moscow",
                "expires_at":int(time.time())+600,"fingerprint":"f"*64}
        cases = [
            ("prepare_reschedule", "confirm_reschedule",
             {"booking_id":9,"resource_id":6,"day":"2026-12-06","time":"14:00"},
             {"old":visit,"new":{"booking_id":9,"resource_id":6,"resource_name":"Иван","day":"2026-12-06","time":"14:00"}}),
            ("prepare_cancellation", "confirm_cancellation",
             {"booking_id":9}, {"old":visit,"new_status":"cancelled"}),
            ("prepare_service_change", "confirm_service_change",
             {"booking_id":9,"service_id":8},
             {"old":{**visit,"price":1500,"estimated_price":1500},
              "new":{"booking_id":9,"service_id":8,"service_name":"Массаж","duration_minutes":30,"price":900}}),
        ]
        for name,expected,selection,details in cases:
            with self.subTest(operation=name):
                op = booking_mcp.AGENT_OPERATIONS[name]
                args = op.input_model.model_validate(selection)
                preview = op.output_model.model_validate({**base,**details})
                public = seal_preview(op,7,17,args,preview)
                self.assertNotIn("fingerprint",public)
                commit_op,commit = resolve_preview(public["operation_ref"],7,17)
                self.assertEqual(commit_op.name,expected)
                self.assertEqual(commit.model_dump(mode="json",exclude={"request_id","fingerprint","expires_at"}),selection)
                bad = op.output_model.model_validate({**base,**details,"business_id":18})
                with self.assertRaises(HTTPException):
                    seal_preview(op,7,17,args,bad)

    def test_trusted_approval_requires_separate_bound_credential(self):
        from web.api.booking_mcp_preview import seal_preview
        from starlette.responses import JSONResponse
        import time
        op = booking_mcp.AGENT_OPERATIONS["prepare_cancellation"]
        args = op.input_model.model_validate({"booking_id":9})
        visit = {"booking_id":9,"client_name":"Марина","service_id":4,"service_name":"Стрижка",
                 "resource_id":5,"resource_name":"Алексей","day":"2026-12-05","time":"12:00",
                 "duration_minutes":60,"status":"confirmed","version":1}
        preview = op.output_model.model_validate({"business_id":17,"timezone":"Europe/Moscow",
            "expires_at":int(time.time())+600,"fingerprint":"f"*64,"old":visit,"new_status":"cancelled"})
        displayed = seal_preview(op,7,17,args,preview)
        ref = displayed["operation_ref"]
        _, commit = resolve_preview(ref,7,17)
        receipt = {"business_id":17,"request_id":commit.request_id,"booking_id":9,"cancelled":True}
        url = "/internal/booking-approval/"
        def post(action, token, reference=ref):
            return self.client.post(url+action,headers={"Authorization":"Bearer "+token},
                                    json={"operation_ref":reference})
        confirm = booking_mcp.mint_approval_token(self.scope,ref,"confirm",displayed=displayed)
        result = booking_mcp.mint_approval_token(self.scope,ref,"result")
        with mock.patch.object(booking_mcp.studio_schedule,"studio_cancel_confirm",
                               new_callable=mock.AsyncMock,return_value=JSONResponse(receipt)) as write, \
             mock.patch.object(booking_mcp.studio_schedule,"studio_cancel_result",
                               new_callable=mock.AsyncMock,return_value=JSONResponse(receipt)) as read:
            self.assertEqual(post("confirm",self.token).status_code,401)
            self.assertEqual(post("confirm",result).status_code,403)
            self.assertEqual(post("confirm",confirm,ref+"x").status_code,403)
            foreign = booking_mcp.mint_approval_token(booking_mcp.ActorScope(8,17),ref,"confirm",displayed=displayed)
            self.assertEqual(post("confirm",foreign).status_code,403)
            with self.assertRaises(ValueError):
                booking_mcp.mint_approval_token(self.scope,ref,"confirm")
            altered = booking_mcp.mint_approval_token(self.scope,ref,"confirm",displayed={**displayed,"new_status":"confirmed"})
            self.assertEqual(post("confirm",altered).status_code,403)
            write.assert_not_awaited()
            from fastapi import HTTPException
            original_decode = booking_mcp._decode_scope
            attempts = 0
            def expire_before_write(*args, **kwargs):
                nonlocal attempts
                attempts += 1
                if attempts == 2:
                    raise HTTPException(401, "Expired")
                return original_decode(*args, **kwargs)
            with mock.patch.object(booking_mcp,"_decode_scope",side_effect=expire_before_write):
                self.assertEqual(post("confirm",confirm).status_code,401)
            write.assert_not_awaited()
            response = post("confirm",confirm)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json(),receipt)
            self.assertEqual(write.await_args.kwargs["body"],commit)
            self.assertEqual(post("result",result).json(),receipt)
            self.assertEqual(read.await_args.kwargs["request_id"],commit.request_id)
            self.assertEqual(write.await_count,1)
            self.role.side_effect = lambda *a: None
            self.assertEqual(post("confirm",confirm).status_code,403)
            self.assertEqual(write.await_count,1)

    def test_unexpected_error_is_redacted_and_integer_coercion_rejected(self):
        self.initialize()
        with mock.patch.object(booking_mcp.studio_schedule,"studio_booking_options",new_callable=mock.AsyncMock) as read:
            for bad in (True, "4", 4.0):
                reply = self.request("tools/call",{"name":"booking_options","arguments":{"service_id":bad}}).json()
                self.assertTrue("error" in reply or reply["result"]["isError"])
            read.assert_not_awaited()
            read.side_effect = RuntimeError("private database data 79990000001")
            reply = self.request("tools/call",{"name":"booking_options","arguments":{}}).json()
            self.assertTrue(reply["result"]["isError"])
            self.assertNotIn("79990000001",json.dumps(reply))

    def test_secrets_must_be_distinct(self):
        with mock.patch.dict(os.environ, {"BOOKING_MCP_APPROVAL_KEY":SIGNING}):
            self.assertEqual(self.request("tools/list").status_code,503)

    def test_token_is_scoped_and_expires(self):
        with mock.patch.object(booking_mcp.time,"time",return_value=100):
            token = booking_mcp.mint_token(self.scope,ttl=1)
        self.assertEqual(self.request("tools/list",headers={**self.headers,"Authorization":"Bearer "+token}).status_code,401)
        with self.assertRaises(ValueError):
            booking_mcp.mint_token(self.scope,ttl=121)


if __name__ == "__main__":
    unittest.main()
