# Booking MCP P2.1 — private read-only server

Depends on the Booking API v1 contract (PR #252). The server uses the official
MCP Python SDK 2.3.0 and exposes Streamable HTTP at /mcp. It is not mounted on
the public BookingBot API and has no deployment or reverse-proxy change.

## Local startup
Install the existing backend dependencies and the optional MCP SDK:
```sh
pip install -r requirements.txt -r web/api/requirements.txt -r web/api/requirements-booking-mcp.txt
uvicorn web.api.booking_mcp:app --host 127.0.0.1 --port 8091
```
Configure DATABASE_URL, STUDIO_INTERNAL_KEY and a separately generated
BOOKING_MCP_SIGNING_KEY (at least 32 characters) using the existing secret
management system. Do not reuse the Studio or public JWT key. Do not log tokens,
publish the port, or expose it through the public reverse proxy.

A trusted host authenticates the real user, selects the business and obtains
a short-lived signed token through mint_token(ActorScope(user_id,business_id)).
The function is a private Python helper, not an HTTP endpoint. It must not be
given model-selected identities. Token TTL is at most 120 seconds. The
server verifies the token's signature, issuer, audience and lifetime, then
reuses BookingBot's live role check and active business check. Each read is
scoped by this authenticated context, and access is checked again before
releasing the result. Authentication also covers discovery requests.

This is an internal service credential, not an OAuth authorization server.
A production host integration, private transport/network boundary and
external OAuth flow (if needed) are subsequent work. Do not connect external
clients directly to this pilot.

## Available MCP tools

- booking_options: catalogue, resources, service-specific available slots;
- find_contacts: contact search or exact contact key, masked phone only;
- list_bookings: list visits or read a selected visit.

The tool list and input/output schemas are derived from Booking API v1. The
server delegates to the existing Studio route functions; no parallel slot
engine, CRM database, or write implementation. No raw schedule endpoint,
full phone search, private contact form, preparation, confirmation, payment,
or receipt tool is exposed by this first read-only slice.

## Verification

The Booking MCP protocol GitHub Actions workflow installs the pinned SDK and
runs the HTTP JSON-RPC tests with the existing Studio route integration suite.
The MCP transport tests mock database sessions and the selected route results;
the existing Studio integration tests exercise the real database/route logic
on SQLite. Production PostgreSQL, actual host token issuance and network
integration must be tested separately.

## Next
P2.2: add safe structured preparation results with trusted server-held
preview metadata; design a user-bound approval mechanism for confirmations,
reuse the existing request ID and receipt checks. Do not expose a raw write
tool, preview fingerprint or model-controlled approval. Then P3 shared UI SDK.
