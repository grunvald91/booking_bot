# P4.3 — admin PWA structured MCP confirmation

Depends on BookingBot #256 and Growth #564. The admin schedule mounts the
same Booking UI SDK card core for original booking_operation/booking_preview
blocks. The optional explanation uses the SDK collapsible when registered,
or the browser's native details element in the PWA; this is presentation
only, not a second booking implementation.

The host passes the exact displayed immutable preview, confirmation ID and
revision to the existing authorized confirm relay. No text parsing, raw
fingerprint, approval signing key or direct model write. Only a validated
BookingBot receipt is presented as success. Legacy blocks remain separate
during cutover; malformed structured blocks do not render legacy approval.

Before submitting a structured confirmation the PWA persists an unresolved
record containing the opaque confirmation and session identifiers, operation
and selected schedule context (plus booking ID for existing visits), scoped
by the current JWT subject and company. No customer names, phone, preview
or operation reference are persisted in localStorage. The JWT subject is
only a storage namespace; server authentication and conversation ownership
remain authoritative. A failed storage write prevents sending confirmation.
After a lost response/reload, the user can request only the receipt for the
same stored confirmation via the authenticated relay. A missing receipt is
not proof that the booking failed. The pending marker remains until a valid
receipt. Recovery distinguishes a never-accepted confirmation from an accepted operation with unknown outcome. The user can explicitly dismiss a never-accepted card under the server row lock; a delayed acceptance cannot execute it. Accepted operations with no receipt remain unresolved and require manual schedule review/support. A browser without
localStorage cannot approve structured cards. Account changes invalidate
active recovery requests.

The browser regression uses mocked STT/dispatcher/receipts and actual
MediaRecorder, pointer and SDK interactions on mobile/desktop. It covers the
exact display payload, synthetic-click rejection, verified success, ambiguous
gateway response, reload and receipt-only recovery. It is not a real
two-service production smoke. The mode remains disabled in Growth until
deployment/network/secret setup and cross-repository tests are verified.

## P4 architecture review gate

The default dispatcher uses its typed structured JSON decision layer. P4.4 adds opt-in native model function calling; the host invokes authorized MCP tools independently of the model. The two services must be tested together on the actual private deployment topology with separate credentials, including live role, original preview, confirmation and durable receipt. No production activation is implied by isolated CI success.
