# Booking UI SDK v1 — P3.1

Stacked on Booking MCP P2 (PR #253). This is a private reusable browser
package, not a second booking engine or a replacement for the existing API.

- Shared contract parser and card projection for all four prepare operations.
- A framework-neutral DOM mount for an accessible confirmation card with
  visible before/after fields, explicit confirmation, expiry, uncertain
  outcome and receipt recovery.
- A reusable labelled picker for verified contact/service/resource/slot
  choices; native selection, no invented identifiers.
- Actual @ui-sdk/web collapsible for optional explanatory text. Required
  booking details never collapse. Pin the same beta.5 core/web versions as
  the existing Studio pilot, to avoid a cross-app beta upgrade in this PR.
- Compact mobile layout and scoped theme tokens, no global styles or network
  requests. CSS and JS emitted separately by esbuild.

## Host contract

Use the original trusted MCP structuredContent (not model-generated HTML,
text or arguments) and the independently authenticated business ID.

```js
import {mountBookingCard} from "@servgo/booking-ui-sdk";
import "@servgo/booking-ui-sdk/styles.css";

const mounted = mountBookingCard(container, {
  operation: "prepare_booking",
  preview: originalStructuredContent,
  businessId: currentBusinessId,
  onConfirm: async ({operation, preview}) => {
    // Host authorizes a real click on the current card and sends the
    // original immutable preview to its trusted server. Return the actual
    // BookingBot receipt, not a text success message.
    return await hostConfirm(operation, preview);
  },
  onReceipt: ({operation, preview}) => hostReceipt(operation, preview),
  onEdit: ({operation, preview}) => hostPrepareAgain(operation, preview),
});
// Unmount on company/session/card changes:
mounted.destroy();
```

The example host functions are interfaces, not implemented services.
The SDK does not hold keys, mint approval tokens, expose agent actions or
grant authorization. Browser click guards are UX defense only; the trusted
server must independently authenticate user/session, verify active card
revision, original display attestation and explicit consent. Host must
preserve the unresolved operation reference across reload and company/session
transitions, block superseded approvals, and recover actual receipts. Never
retry automatically on unknown result. The host must correlate the receipt
to the exact request on the server; the UI validates only its public shape,
business, operation flag and existing booking ID.

No production host integration, package distribution to Growth, real chat
or admin PWA migration, draft workflow orchestration, real database operation
or release yet. The initial picker is intentionally generic; domain-specific
filtering, private contact entry, date and availability refresh belong to
host adapters and the shared booking service.

## Test
```sh
cd web/booking_ui_sdk
npm install
npm test
npm run build
npx playwright install chromium
node tests/browser.mjs
```
Browser coverage uses synthetic preview/receipt fixtures and real interactions.
The server-side P2 integration tests are separate. P3.2 will connect this
package to the host interfaces and complete the shared draft flow; P4 will
migrate the dispatcher to the MCP client with verified user approval.
