"""Internal MCP for BookingBot. Read and prepare only; no model-visible mutation tools.

Run separately from the public booking API; never expose this private service
through the public reverse proxy. The trusted host supplies a short-lived,
actor-and-tenant-bound service token, not a model argument.
"""
import json
import os
import time
from dataclasses import dataclass

from fastapi import HTTPException
from jose import JWTError, jwt
from mcp.server import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from .booking_contract import BOOKING_CONTRACT_VERSION, BOOKING_OPERATIONS
from .database import Business, async_session
from .booking_mcp_preview import seal_preview, public_preview_schema
from .routes import studio_schedule

AUDIENCE = "servgo-booking-mcp"
ISSUER = "servgo-trusted-host"
MAX_TTL = 120
AGENT_OPERATIONS = {op.name: op for op in BOOKING_OPERATIONS
                    if op.audience == "agent" and op.phase in ("read", "prepare")}
READ_OPERATIONS = {name: op for name, op in AGENT_OPERATIONS.items() if op.phase == "read"}
DESCRIPTIONS = {
    "booking_options": "List active services, resources and, with service_id and day, live available slots (Moscow time).",
    "find_contacts": "Find CRM contacts by name or last four phone digits, or by an exact contact key. Returns masked phone only.",
    "list_bookings": "List active visits by date or contact, or read one exact booking by ID.",
    "prepare_booking": "Prepare a new booking using verified contact, service, resource, date and time. Does not create a booking; show the preview for separate user approval.",
    "prepare_reschedule": "Prepare a change of time, date or resource of an existing booking. Does not change the booking.",
    "prepare_cancellation": "Prepare cancellation of one exact existing booking. Does not cancel it.",
    "prepare_service_change": "Prepare a service change on an existing booking. Does not change it.",
}
HANDLERS = {
    "booking_options": "studio_booking_options",
    "find_contacts": "studio_booking_contacts",
    "list_bookings": "studio_move_list",
    "prepare_booking": "studio_booking_preview",
    "prepare_reschedule": "studio_move_preview",
    "prepare_cancellation": "studio_cancel_preview",
    "prepare_service_change": "studio_service_preview",
}


@dataclass(frozen=True)
class ActorScope:
    user_id: int
    business_id: int


def _signing_key():
    key = os.getenv("BOOKING_MCP_SIGNING_KEY", "")
    if len(key) < 32 or key == os.getenv("STUDIO_INTERNAL_KEY", "") or key == os.getenv("JWT_SECRET", ""):
        raise HTTPException(503, "MCP is not configured")
    return key


def mint_token(scope: ActorScope, ttl: int = 60) -> str:
    """Trusted server-side helper only; no HTTP endpoint exposes token minting."""
    if (type(scope.user_id) is not int or scope.user_id <= 0
            or type(scope.business_id) is not int or scope.business_id <= 0
            or type(ttl) is not int or not 1 <= ttl <= MAX_TTL):
        raise ValueError("Invalid MCP scope")
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": str(scope.user_id),
                       "biz": scope.business_id, "iat": now, "exp": now + ttl},
                      _signing_key(), algorithm="HS256")


def actor_scope(headers: Headers) -> ActorScope:
    key = _signing_key()
    auth = headers.getlist("authorization")
    if len(auth) != 1 or not auth[0].startswith("Bearer ") or len(auth[0]) > 4096:
        raise HTTPException(401, "MCP authentication required")
    try:
        claims = jwt.decode(auth[0][7:], key, algorithms=["HS256"],
                            audience=AUDIENCE, issuer=ISSUER,
                            options={"require_exp": True, "require_iat": True,
                                     "require_sub": True, "require_aud": True, "require_iss": True})
        now = int(time.time())
        uid = int(claims["sub"])
        biz, iat, exp = claims["biz"], claims["iat"], claims["exp"]
        if (uid <= 0 or str(uid) != claims["sub"] or type(biz) is not int or biz <= 0
                or type(iat) is not int or type(exp) is not int
                or not iat <= now < exp <= iat + MAX_TTL):
            raise ValueError
        return ActorScope(uid, biz)
    except (JWTError, ValueError, TypeError, KeyError, OverflowError):
        raise HTTPException(401, "Invalid MCP token") from None


def _request_actor(ctx):
    if ctx.request is None:
        raise HTTPException(401, "MCP HTTP authentication required")
    return actor_scope(ctx.request.headers)


async def _check_actor(db, scope):
    key = os.getenv("STUDIO_INTERNAL_KEY", "")
    await studio_schedule._booking_actor(db, scope.business_id, scope.user_id, key)
    business = await db.get(Business, scope.business_id, populate_existing=True)
    if business is None or not business.is_active:
        raise HTTPException(403, "Business unavailable")
    return key


def _failure(code, message):
    return CallToolResult(is_error=True, content=[
        TextContent(type="text", text=json.dumps({"code": code, "message": message}, ensure_ascii=False))
    ])


async def list_tools(ctx, params):
    scope = _request_actor(ctx)
    async with async_session() as db:
        await _check_actor(db, scope)
    return ListToolsResult(tools=[
        Tool(name=op.name, description=DESCRIPTIONS[op.name],
             input_schema=op.input_model.model_json_schema(),
             output_schema=public_preview_schema(op) if op.phase == "prepare" else op.output_model.model_json_schema(),
             annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                         idempotent_hint=op.phase == "read", open_world_hint=False))
        for op in AGENT_OPERATIONS.values()
    ])


async def call_tool(ctx, params):
    try:
        scope = _request_actor(ctx)
        op = AGENT_OPERATIONS.get(params.name)
        if op is None:
            return _failure("unknown_tool", "This tool is not available in the booking MCP.")
        arguments = op.input_model.model_validate(params.arguments or {})
        if op.name == "find_contacts" and sum(c.isdigit() for c in arguments.q) > 4:
            return _failure("invalid_input", "Use a client name or only the last four phone digits.")
        async with async_session() as db:
            key = await _check_actor(db, scope)
            handler = getattr(studio_schedule, HANDLERS[op.name])
            values = {"body": arguments} if op.phase == "prepare" else arguments.model_dump()
            response = await handler(**values, business_id=scope.business_id,
                                     user_id=scope.user_id, x_studio_key=key, db=db)
            if response.status_code != 200:
                return _failure("unavailable", "BookingBot did not return a successful result.")
            data = op.output_model.model_validate_json(response.body)
            if data.business_id != scope.business_id:
                return _failure("invalid_result", "BookingBot returned an unexpected company.")
            # Check live role again with a fresh transaction before releasing data.
        async with async_session() as db:
            await _check_actor(db, scope)
        result = (seal_preview(op, scope.user_id, scope.business_id, arguments, data)
                  if op.phase == "prepare" else data.model_dump(mode="json"))
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
                              structured_content=result)
    except ValidationError:
        return _failure("invalid_input_or_result", "Booking parameters or result did not match the contract.")
    except HTTPException as exc:
        # Never forward raw exceptions or database/private contact values.
        code = {401:"authentication_required", 403:"permission_denied", 404:"not_found",
                409:"conflict", 410:"expired", 422:"invalid_input", 503:"unavailable"}.get(exc.status_code, "unavailable")
        return _failure(code, "BookingBot could not complete this operation. Check access or parameters.")


def create_app():
    server = Server("ServGo Booking", version=BOOKING_CONTRACT_VERSION,
                    on_list_tools=list_tools, on_call_tool=call_tool)
    transport = server.streamable_http_app(stateless_http=True, json_response=True)

    async def app(scope, receive, send):
        if scope["type"] != "http":
            await transport(scope, receive, send)
            return
        headers = Headers(scope=scope)
        try:
            # This private service is not a browser endpoint.
            if headers.get("origin") is not None:
                raise HTTPException(403, "Browser origins are not allowed")
            actor_scope(headers)
        except HTTPException as exc:
            await JSONResponse({"error": exc.detail}, status_code=exc.status_code,
                headers={"Cache-Control": "no-store", **({"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else {})})(scope, receive, send)
            return

        async def private_send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [(k,v) for k,v in message.get("headers", [])
                            if k.lower() != b"cache-control"] + [(b"cache-control", b"private, no-store")]}
            await send(message)

        await transport(scope, receive, private_send)

    return app


app = create_app()
