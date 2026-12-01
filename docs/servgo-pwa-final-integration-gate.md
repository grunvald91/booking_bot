# ServGo PWA — final integration gate (2026-12-01)

## Verified before this candidate
- BookingBot #233, [frontend release](https://github.com/grunvald91/booking_bot/actions/runs/46633687238), success.
- Growth #535, [production release attempt 2](https://github.com/grunvald91/Ai_growth_os/actions/runs/46634376155/attempts/2), success.
- Growth [push transport contract, attempt 2](https://github.com/grunvald91/Ai_growth_os/actions/runs/46629348570/attempts/2), success: enabled sender, schema, shared key and receiver rejection of invalid input. No actual push delivered.
- [Mail live smoke](https://github.com/grunvald91/booking_bot/actions/runs/46674800181), success after later Mail release.

## Candidate regression tests (not yet verified)
- Real Chromium on the built local SPA: two tabs share cache; observed 403 clears visible and stored records; offline reload cannot restore revoked records; fresh authorized online response restores them.
- Synthetic private Growth and Mail navigation uses the actual service worker; private HTML is not in CacheStorage and offline reload displays the neutral fallback.
- Anonymous live HTTP smoke covers the shared root manifest identity, runtime, CSS, offline asset list, CRM/Studio/Mail shell entry routes, protected endpoints and independent legacy domains. No real credentials, authenticated sessions, paid AI calls, emails, bookings or notification delivery.

## Manual acceptance still required
1. Installed Android and iOS: client -> CRM -> Studio -> Mail (owner only) -> CRM, same app window, back/refresh, dark/light/system.
2. Actual permitted client/master/administrator accounts: saved schedule, airplane-mode cold launch, seven-day retention, reconnected updates, logout; second account cannot see the previous account's data.
3. On a test account with notifications explicitly enabled: test booking notice, Studio completion/failure, Mail reply; tap each, confirm correct canonical landing and permission recheck. Do not send to live customers or trigger paid generation for acceptance.
4. Existing legacy Growth/Mail sessions and bookmarked links; verify authenticated access without forced migration.

Scope: tests/docs only, no production code/flags or SMENA changes. Do not confuse browser simulation or anonymous HTTP checks with installed-device or authenticated production acceptance.
