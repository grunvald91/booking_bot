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
