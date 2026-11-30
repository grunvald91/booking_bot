# ServGo PWA remaining public/CRM sections — source audit

## Integrated in this change
- Public server-rendered company blog index and article: canonical root manifest and shared runtime, same-origin-only script/worker/manifest CSP, original canonical SEO/JSON-LD preserved. No new cache rules.
- The SPA route inventory is verified against the shared index.html shell and policy registry in PWA CI. CRM schedule, analytics, employees, client account, booking, public company, legal and subscription screens already share the root runtime; this is source verification, not installed-browser proof.

## Explicitly separate integration
- SMENA: grunvald91/SMENA README and package.json describe a Telegram Serverless Mini App, independent database/auth, Telegram camera and ECDSA-signed QR. The kiosk at smena.servgo.ru is a separate origin, not an ordinary CRM SPA screen. Do not copy its manifest, worker, keys or tokens into the CRM. Need a canonical /workspace/shifts UI and server-verified tenant/employee identity mapping, server-side authenticated bridge or approved backend migration, attendance challenge and camera validation, payroll permission checks, no offline write/replay, and live device testing. No user/tenant data migration in this PR.
- Onboarding: webapp/onboarding_requests.py builds links on promo.servgo.ru by default. Existing static form stores drafts locally and submits to its existing API. Need a canonical route and review of draft isolation/retention, server auth for request review, legacy links and deployment mapping before enabling the same-origin workspace. Do not add a competing manifest to the promo origin.
- External payment/OAuth/Telegram and signed unsubscribe/status links retain their existing purpose and safety. They are not independent installed apps.

## Acceptance
Green PWA CI, live public blog smoke (including canonical URL and CSP), and real authenticated navigation are still required. No claim that all platform sections are already deployed or work offline.
