# P3.2 — shared Booking UI SDK in admin schedule

Stacked on the P3.1 SDK branch (PR #254). The previously tested admin voice
and draft changes from PR #242 are included in this integration branch, not
merged into main. Their concurrent-slot test is retained alongside the MCP
integration tests. The Growth-side draft contract from PR #549 is needed for
the existing dispatcher draft scenario; this branch does not deploy Growth.

The admin draft now mounts the same framework-neutral Booking SDK picker for
contact, service and resource. It passes server-offered choices, the current
selection and busy state. React owns local draft state, and the existing
dispatcher refreshes availability and prepares confirmation. Private phone
handling, date/time editing, suggested times, and the existing authoritative
server confirmations are preserved.

The picker module has no new runtime package dependency for the current PWA
build; it imports shared SDK source and scoped CSS. It does not interpret
model text or authorize a write. Native select changes only update local
draft state; a separate existing confirmation remains necessary.

The new structured MCP confirmation card exists in the SDK but is not mounted
in production until the trusted host actually returns the original MCP preview
and verifies the user-approved card revision. Do not convert legacy textual
confirmation details into a synthetic MCP preview. Next P4: wire the real
MCP client and trusted approval/receipt host, then switch the confirmation
renderer and integrate the shared SDK in Studio. No production deployment
or public API activation in this branch.
