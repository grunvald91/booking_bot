# Booking MCP P2 — private read and prepare server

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

## Production transport gate

The host TCP port 8091 is already used by Growth. Do not start a second listener on that port. The coordinated candidate tests the same Streamable HTTP and trusted approval endpoints over a private Unix socket as well as local TCP. For the host-to-container topology, provision a dedicated systemd MCP service with Uvicorn `--uds /run/servgo-booking-mcp/mcp.sock` and mount only its restricted directory into Growth API. Keep the existing logical HTTP Host, distinct signing keys, and no public proxy. Verify socket ownership/mode and access from the actual container before activation. The production unit, secret provisioning, mount and deployment smoke are not provided by this test-only change.

## Available MCP tools

- booking_options: catalogue, resources, service-specific available slots;
- find_contacts: contact search or exact contact key, masked phone only;
- list_bookings: list visits or read a selected visit;
- prepare_booking, prepare_reschedule, prepare_cancellation, prepare_service_change:
  typed signed previews without a booking write.

The tool list and input/output schemas are derived from Booking API v1. The
server delegates to the existing Studio route functions; no parallel slot
engine, CRM database, or write implementation. No raw schedule endpoint,
full phone search, private contact form, confirmation, payment,
or receipt tool is exposed to the model.

## Verification

The Booking MCP protocol GitHub Actions workflow installs the pinned SDK and
runs the HTTP JSON-RPC tests with the existing Studio route integration suite.
The MCP transport tests mock database sessions and selected route results;
the Studio integration suite also exercises a real MCP prepare → approve →
receipt → replay path on SQLite, using the existing database and booking handlers. Production PostgreSQL, actual host token issuance and network
integration must be tested separately.

## P2.2: preview and trusted approval

Set BOOKING_MCP_PREVIEW_KEY to an independently generated Fernet key; set
BOOKING_MCP_APPROVAL_KEY to a separate secret of at least 32 characters.
No database migration or in-memory cross-worker state is needed: the opaque
operation_ref seals the exact selection, BookingBot fingerprint, expiry and
stable request_id and a digest of the original displayed fields in authenticated ciphertext. Its contents cannot be edited
by the model. It is not consent, and is not sufficient to make a write.

The host must render the original structured tool result directly, not a
model-generated description, and bind the actual authenticated UI approval
of that exact card to the reference. Only then may the trusted host call
mint_approval_token(scope, reference, 'confirm', displayed=original_card) and POST {operation_ref}
with its separate bearer credential to /internal/booking-approval/confirm.
The receipt-only route /internal/booking-approval/result requires a token
bound to action 'result'. Both are private loopback endpoints, not MCP tools.
The token is scoped to the same user, company, exact reference and action.
Confirmation also verifies the signed digest of the exact displayed data against
its sealed original. The host needs only the approval signing key, not the
preview encryption key. The host must still validate that the user approved
that original card, not a model-generated reconstruction.
BookingBot performs the existing signed preview, expiry, authorization,
resource locking, receipt and idempotency checks. The host should check the
receipt after an ambiguous response, not automatically retry a write.
Never send approval keys, approval tokens or raw fingerprints to the model.

Host-side authentication, actual click handling and rejection of superseded
cards still need implementation during UI/dispatcher integration. These
private endpoints do not by themselves prove that a user clicked. No public
proxy, deployment, external OAuth, client booking or payment work is included.

## Next
P3: shared UI SDK and safe rendering of original prepared tool results.
P4: host-side MCP integration, verified user approvals and end-to-end testing.
