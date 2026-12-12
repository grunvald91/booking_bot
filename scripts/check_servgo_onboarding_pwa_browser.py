"""Isolated browser regression for the canonical onboarding UI. No production submission."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import base64
import hashlib
import hmac
import json
from pathlib import Path
import threading
from playwright.sync_api import sync_playwright, expect

DIST = Path(__file__).resolve().parents[1] / "web/frontend/dist"


def main():
    assert (DIST / "onboarding.html").is_file()
    assert (DIST / "onboarding-altcha-1.5.1.js").is_file()
    assert (DIST / "onboarding-altcha-license.txt").is_file()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(DIST)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/onboarding.html"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in (320, 390, 1440):
                mobile = width < 500
                context = browser.new_context(viewport={"width": width, "height": 780},
                                              is_mobile=mobile, has_touch=mobile,
                                              reduced_motion="reduce", service_workers="block")
                page = context.new_page()
                page.on("dialog", lambda dialog: dialog.accept())
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                submissions = []
                challenges = []

                def challenge(route):
                    # Real bundled widget solves a tiny deterministic offline
                    # SHA-256 challenge; no production traffic or fake UI state.
                    salt = f"{len(challenges) + 1:036x}"
                    number = len(challenges) + 2
                    digest = hashlib.sha256(f"{salt}{number}".encode()).hexdigest()
                    signature = hmac.new(b"local-browser-fixture", digest.encode(), hashlib.sha256).hexdigest()
                    data = {"algorithm": "SHA-256", "salt": salt, "challenge": digest,
                            "signature": signature, "maxnumber": 20}
                    challenges.append((data, number))
                    route.fulfill(json=data, headers={"Cache-Control": "no-store"})

                def mock(route):
                    submissions.append(json.loads(route.request.post_data))
                    if len(submissions) == 1:
                        route.fulfill(status=503, content_type="application/json",
                                      body='{"error":"Test transport unavailable"}')
                    else:
                        route.fulfill(status=201, content_type="application/json",
                                      body='{"saved":true,"email_sent":true,"request_id":"TEST0001"}')

                page.route("**/api/landing/connect-request?intake=challenge&scope=onboarding", challenge)
                page.route("**/api/landing/connect-request?onboarding=submit", mock)
                page.goto(url)
                expect(page.locator("#submitBtn")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2"), f"horizontal overflow at {width}"
                assert page.locator("#themeBtn").bounding_box()["height"] >= (44 if mobile else 40)
                name = page.locator('[data-field="Название бизнеса"]')
                if mobile:
                    assert name.evaluate("(el) => parseFloat(getComputedStyle(el).fontSize)") >= 16
                name.fill("Мастерская — длинное название организации")
                page.locator('[data-field="Ответственный за запуск"]').fill("Тестовый пользователь")
                page.locator('[data-field="Контакт для настройки"]').fill("test@example.invalid")
                page.locator("#sendConsent").check()
                widget = page.locator("altcha-widget")
                checkbox = widget.locator('input[type="checkbox"]')
                expect(checkbox).to_be_visible(timeout=15000)
                page.evaluate("""() => {
                    window.__testCaptchaState = '';
                    document.querySelector('altcha-widget').addEventListener('statechange',
                        e => { window.__testCaptchaState = e.detail.state; });
                }""")

                def verify_widget():
                    checkbox.click()
                    page.wait_for_function("() => window.__testCaptchaState === 'verified'", timeout=15000)

                # No proof: a legitimate UI guard must prevent even the mocked POST.
                page.locator("#submitBtn").click()
                expect(page.locator("#submitStatus")).to_contain_text("Я не робот")
                assert not submissions
                verify_widget()
                page.locator("#submitBtn").click()
                expect(page.locator("#submitStatus")).to_contain_text("Test transport unavailable")
                expect(checkbox).not_to_be_checked()
                # A consumed challenge cannot be silently reused after failure.
                page.locator("#submitBtn").click()
                expect(page.locator("#submitStatus")).to_contain_text("Я не робот")
                assert len(submissions) == 1
                verify_widget()
                page.locator("#submitBtn").click()
                expect(page.locator("#submitStatus")).to_contain_text("TEST0001")
                assert len(submissions) == len(challenges) == 2
                assert submissions[0]["idempotency_key"] == submissions[1]["idempotency_key"]
                for submission, (issued, number) in zip(submissions, challenges):
                    proof = json.loads(base64.b64decode(submission["altcha"], validate=True))
                    assert all(proof[k] == issued[k] for k in ("algorithm", "salt", "challenge", "signature"))
                    assert proof["number"] == number
                assert submissions[0]["altcha"] != submissions[1]["altcha"]
                assert not page.evaluate("Object.keys(localStorage).some(k=>k.includes('onboarding'))")
                page.reload()
                expect(name).to_have_value("")
                assert not errors, errors
                context.close()
                print(f"ONBOARDING_UI={width}px PASS", flush=True)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
