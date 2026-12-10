# P9 — private Booking MCP production rollout

The production preflight workflow is read-only and uses the existing pinned SSH
helper. It records effective host/container identities, package versions,
presence (not values) of required runtime configuration, and socket ownership.
An absent socket or SDK is a preparation item, not an instruction to create it.
No booking or customer data is queried.

Growth deploy.json has an explicit booking_mcp_mode: disabled (default), staged,
read, prepare, native. Do not select staged until the private service and keys
exist. Only the API container receives the socket mount and signing/approval
keys. No TCP listener or public reverse proxy is needed.

After verifying preflight, provision a dedicated systemd service, restricted
socket directory and an independent dependency environment. Use the verified
effective identity of the existing Booking API and the verified host-mapped
Growth API identity; do not assume root or grant world access. Preserve existing
Booking API environment and provision separate read, approval and preview keys
through root-only server configuration. The preview key stays on BookingBot.

Before enabling MCP, verify the existing API and Growth health, authorized
socket discovery and rejection without authentication, then the trusted
preview/approval/receipt chain with disposable test data. Preserve rollback to
the previous compose release and do not retry an uncertain booking write.

The current candidate prepares the Growth overlay and read-only inventory.
Installing the service, keys and compatible base image, releasing Booking API
backend files (the frontend workflow alone does not deploy them), and actual
production smoke are separate remaining steps. Do not merge simply to trigger
an uncoordinated frontend deployment.

## Staging assets

Production preflight confirmed both existing processes use UID/GID 0.
The new socket unit owns a 0700 root directory and 0600 root socket; the
service accepts that listener via Uvicorn --fd 3. It reads a whitelist
of required runtime settings from the existing Booking API process at startup.
Signing and approval keys come from the Growth root-only handoff; the preview
key is independent and stored only in BookingBot's root-only directory.
The separate .mcp-venv avoids modifying the live API environment.

After the reviewed backend release and explicit Growth key provisioning,
run scripts/stage_booking_mcp.py on the host from the reviewed checkout.
Without --apply it verifies only; --apply installs the private environment,
units and preview key without starting or enabling either unit. Do not start
the units until CI, backend release, credentials and permissions are verified.
Actual host installation and activation remain separate.

## Coordinated backend release
Use Booking MCP guarded backend release (read-only by default). It checks the
six changed backend files and five unchanged shared dependencies against
reviewed bytes and refuses drift. Apply is restricted to main; it backs up
only changed files, checks Growth receipt route readiness, restarts the
existing API, checks health and anonymous relay protection, and rolls back
on failure. Do not merge the Booking PR without the existing
[defer-servgo-frontend-release] merge marker; the regular frontend release
must wait for both backend components. Growth needs its existing manual
prepare=true dependency path before the new runtime deploys.


The December 10 read-only preflight found SSO source-byte drift without
differences in the diagnostic top-level definitions or module context.
The guard now permits only this one unchanged dependency when the complete
ordered Python AST (including type comments) and compilation checks agree;
the server file is preserved, not uploaded. All other unchanged dependencies
still require exact bytes. A new preflight must confirm the complete check.

The live order diagnostic established that the existing production SSO module
places _businesses_for_studio and studio_accessible_businesses at the end.
The candidate aligns these two unchanged definitions with that order. The
static route /internal/studio/businesses has no competing parameterized route
in this module, and the helper is resolved at request time, after module import.
No function body or authorization rule is changed. The complete ordered AST
check remains mandatory for nonidentical source bytes; the deployed file is
not overwritten by the MCP release.
