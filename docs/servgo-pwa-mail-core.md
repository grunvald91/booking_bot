# Mail adoption of ServGo PWA Core

Stacked on BookingBot PR #209. Only the two authorized canonical /api/owner-mail/workspace HTML pages receive the root manifest, icon, viewport safe-area metadata and /pwa-core.js. Legacy templates, API behavior, SSO authorization, mail cookie scope and no-store headers remain unchanged. No Mail data enters the offline cache. Existing theme script receives theme-color metadata before execution. Installed mode rejects legacy subdomain ticket redirects; ordinary browser retains the server-controlled legacy fallback. No change to gateway flags or production.

Tests: existing owner-only Mail integration tests, strict ticket destination tests and BookingBot PWA CI. Authenticated device and actual cross-module navigation remain acceptance checks.
