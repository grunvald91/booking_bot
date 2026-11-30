# ServGo PWA Core — first runtime slice

Canonical origin: https://servgo.ru. One root manifest, root service worker and explicit id "/"; this matches the existing implicit start_url identity. No change to the launch URL, orientation, account or offline snapshot policy.

Shared public runtime: /pwa-core.js, exposed as window.ServGoPWA. state(), install(), register(), checkForUpdate(). The servgo-pwa-state event exposes current state; data-pwa-mode is browser, installed or telegram. Native install remains untouched until future shared UI calls enableInstallPrompt() before the browser event; custom install is triggered only by a user gesture. The runtime never reloads automatically. The existing worker retains staged activation and its previous offline generation. Only a fixed public asset was added to the cache allowlist.

CRM shell loads the runtime first. Studio, Mail and other server-rendered shells will adopt the same asset in a subsequent PR after canonical delivery is confirmed. No new service worker on legacy subdomains or embedded frames. Loopback remains allowed for isolated development/browser tests. Existing orientation remains unchanged pending mobile/desktop layout checks.

Tests: node --test web/frontend/tests/pwa-core.test.mjs web/frontend/tests/sw-security.test.mjs; existing PWA CI includes Chromium smoke and frontend build. Native iOS install and installed authenticated cross-module navigation are separate acceptance tests.
