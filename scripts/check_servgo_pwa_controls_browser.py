"""Shared install/update dialog browser regression. No real install, account, or live writes."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from playwright.sync_api import sync_playwright, expect

DIST = Path(__file__).resolve().parents[1] / "web/frontend/dist"
HTML = """<!doctype html><html lang="ru" data-theme="dark"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<script defer src="/pwa-core.js"></script></head><body>
<nav class="mail-workspace-links"></nav><div class="sidebar-foot"></div>
<div class="m-more-list"></div><input id="unsaved" value="draft">
</body></html>"""


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(DIST)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, path in [(320, "/api/owner-mail/workspace"), (390, "/studio/products/test"), (1440, "/studio/team")]:
                ctx = browser.new_context(viewport={"width":width,"height":780}, has_touch=width<500,
                                          is_mobile=width<500, reduced_motion="reduce")
                ctx.add_init_script("""(() => {
                  const target = new EventTarget();
                  target.controller = {};
                  target.register = async () => ({update:async()=>{}});
                  Object.defineProperty(navigator,'serviceWorker',{value:target});
                  window.testWorker = target;
                })()""")
                page = ctx.new_page()
                page.route("**"+path, lambda route: route.fulfill(status=200,content_type="text/html; charset=utf-8",body=HTML))
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{server.server_port}"+path)
                assert page.evaluate("document.characterSet") == "UTF-8"
                entry = page.locator("[data-servgo-pwa-entry]").first
                expect(entry).to_be_visible()
                expect(page.locator("dialog.sg-pwa-panel")).to_have_count(0)
                entry.click()
                dialog = page.locator("dialog.sg-pwa-panel")
                expect(dialog).to_be_visible()
                expect(dialog.locator("#sg-pwa-title")).to_have_text("Приложение ServGo")
                expect(dialog.locator("[data-pwa-summary]")).to_have_text("ServGo в браузере")
                expect(dialog.locator("[data-pwa-instructions]")).to_be_visible()
                assert dialog.bounding_box()["width"] <= width
                assert dialog.locator("[data-pwa-check]").bounding_box()["height"] >= 44
                page.evaluate("""() => {
                  const e = new Event('beforeinstallprompt',{cancelable:true});
                  e.prompt=async()=>{window.prompted=true};
                  e.userChoice=Promise.resolve({outcome:'dismissed'});
                  dispatchEvent(e);
                  if(!e.defaultPrevented)throw Error('prompt not captured');
                }""")
                dialog.locator("[data-pwa-install]").click()
                expect(dialog.locator("[data-pwa-message]")).to_contain_text("отменена")
                assert page.evaluate("window.prompted") is True
                expect(dialog.locator("[data-pwa-install]")).to_be_disabled()
                expect(dialog.locator("[data-pwa-instructions]")).to_be_visible()
                page.evaluate("testWorker.controller={};testWorker.dispatchEvent(new Event('controllerchange'))")
                expect(dialog.locator("[data-pwa-refresh]")).to_be_visible()
                page.once("dialog", lambda d: d.dismiss())
                dialog.locator("[data-pwa-refresh]").click()
                expect(page.locator("#unsaved")).to_have_value("draft")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(entry).to_be_focused()
                assert not errors, errors
                ctx.close()
                print(f"PWA_CONTROLS={width}px PASS",flush=True)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
