# Canonical onboarding PWA

The existing promo checklist is the single source of markup. Vite emits a canonical /onboarding.html, linked from the CRM new-business sheet, with root PWA metadata. No extra app, service worker, or private-data cache. No changes to the existing promo form, reviewer endpoint, authorization, mail notification or database. This form requests assisted onboarding; it does not replace direct business creation.

Canonical drafts and retry idempotency keys live only in page memory, never shared persistent storage. Closing/reloading loses unsent data; copy/download/print remain available. Retry with same payload within the open page retains the same key. Legacy form is unchanged. Review of submitted forms and authenticated account-linked durable drafts remain separate work.

The merge gate includes an empty JSON POST to the existing canonical submission endpoint: no consent, no applicant information, no valid submission; the reviewed handler must return its exact validation error before any DB write or email. If canonical routing is not ready, do not merge until the narrow existing transport is verified. Full authenticated reviewer and real device checks remain separate.

## Review sources and scope

Gestures and Mobile Native: https://github.com/emilkowalski/skills/tree/main/skills/gestures and https://github.com/emilkowalski/skills/tree/main/skills/mobile-native. UI SDK https://ui-sdk.dev/. No custom drag or fake handle on a destructive unsaved-data dialog; native keyboard/focus, touch and scroll semantics are used. Mobile controls use >=44px targets where applicable, 16px input text, safe area and reduced motion. Hover capability is gated. Tests cover generated output and isolated 320/390/1440px Chromium with mocked retry and no persistent drafts; real phone testing still required. Existing emailed reviewer link uses request_id query, not path; corrected static viewer parser, kept server authorization and no-store requests. Gateway prerequisite PR #217 must be deployed before this PR can pass live transport CI.
