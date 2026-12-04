# Booking API contract v1 — P1

Status: proposed internal administrative contract; no new public endpoints or database migrations.

## Ownership

`web/api/booking_contract.py` is the canonical typed description of the existing
16 scoped booking operations. Existing handlers in `web/api/routes/studio_schedule.py`
reuse its request models and publish its result models in OpenAPI. The handlers
and their transaction, tenant, slot, receipt and notification semantics are unchanged.
The existing HTTP JSON is tested against those result models using the integration
test client, including routes that return JSONResponse directly.

The operation registry is metadata, not an authorization mechanism or MCP server.
A future adapter must derive actor and business scope from authenticated context,
then call the existing authorization checks; neither identity is an agent argument.

## Phases

- Read: booking_options, find_contacts, list_bookings.
- Prepare: prepare_booking, prepare_reschedule, prepare_cancellation, prepare_service_change.
- Trusted UI only: create_contact, confirm_* and *_result.
- Prepare returns a signed preview. Its raw fingerprint and expiry belong to the
  trusted host, not the LLM's tool output or public UI contract. MCP must project
  safe display data and store the original signed selection in trusted context.
- Confirmation is a separate user action, not an agent tool. Reuse existing
  request_id, exact preview fingerprint, expiry, actor and tenant checks. A failed
  or ambiguous commit is not proof of failure: inspect its receipt and schedule.
- Never expose the broad /internal/studio/schedule read (which includes full phone
  and email) as an agent tool. Private contact creation stays in trusted UI.

The contract covers the current admin single-service flow. It does NOT grant
customer authorization or cover all composite visits, venue tariffs, prepayment
or legal consent. The client API already has its own authenticated booking path;
add customer-specific operations later with independent authorization and tests.
No existing limits or booking business rules are loosened here.

## Transport errors

Keep existing status and detail semantics: 403 permission denied, 404 missing
or inaccessible entity, 409 conflict or changed state, 410 expired preview,
422 invalid/unsupported operation. No blanket automatic mutation retries.
Do not interpret every 409 as a busy slot.

## Verification

Run the existing `tests/test_studio_schedule.py` integration suite; it also checks
the operation registry against FastAPI OpenAPI and validates successful wire
responses without changing their shape. The registry must not publish commit
inputs or private contact creation as model tools.

Next P2: internal authenticated MCP adapter using the operation registry, start
with reads, then prepare operations and trusted host confirmation handling.
P3: shared card contract and UI SDK. No dispatcher migration before adapters and
contract/security tests pass. Production changes require explicit merge/deploy.
