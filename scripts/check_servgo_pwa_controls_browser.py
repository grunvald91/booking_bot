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
<div class="m-more-list"></div><input id="unsaved" value="draft"><button id="explicit-settings">Настройки</button>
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
                expect(page.locator("[data-servgo-pwa-entry]")).to_have_count(0)
                expect(page.get_by_text("Приложение ServGo", exact=True)).to_have_count(0)
                expect(page.locator("dialog.sg-pwa-panel")).to_have_count(0)
                # The public API remains available for an explicit settings caller,
                # but the shared script never inserts menu controls or captures install.
                page.evaluate("""() => {
                  const native = new Event('beforeinstallprompt',{cancelable:true});
                  dispatchEvent(native);
                  if(native.defaultPrevented)throw Error('native prompt suppressed');
                  const button=document.getElementById('explicit-settings');
                  button.addEventListener('click',()=>{ServGoPWA.enableInstallPrompt();ServGoPWA.openSettings(button)});
                }""")
                entry = page.locator("#explicit-settings")
                entry.click()
                dialog = page.locator("dialog.sg-pwa-panel")
                expect(dialog).to_be_visible()
                expect(dialog.locator("#sg-pwa-title")).to_have_text("Установка и обновления")
                expect(dialog.locator("[data-pwa-summary]")).to_have_text("ServGo в браузере")
                expect(dialog.locator("[data-pwa-refresh]")).to_have_text("Обновить страницу")
                expect(dialog.locator("[data-pwa-refresh]")).to_be_enabled()
                page.once("dialog", lambda d: d.dismiss())
                dialog.locator("[data-pwa-refresh]").click()
                expect(page.locator("#unsaved")).to_have_value("draft")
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
                expect(dialog.locator("[data-pwa-refresh]")).to_have_text("Обновить приложение")
                page.once("dialog", lambda d: d.dismiss())
                dialog.locator("[data-pwa-refresh]").click()
                expect(page.locator("#unsaved")).to_have_value("draft")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(entry).to_be_focused()
                assert not errors, errors
                ctx.close()
                print(f"PWA_CONTROLS={width}px PASS",flush=True)
            # A real Studio menu link opts into the shared dialog before install
            # events fire. It has a real fallback URL but must not navigate
            # while the canonical shared runtime can handle the click.
            ctx=browser.new_context(viewport={"width":360,"height":780},has_touch=True,is_mobile=True)
            ctx.add_init_script("""(() => {
              const sw=new EventTarget();
              sw.controller={};sw.register=async()=>({update:async()=>{}});
              Object.defineProperty(navigator,'serviceWorker',{value:sw});
              const match=window.matchMedia.bind(window);
              window.matchMedia=q=>q==='(display-mode: standalone)'?{matches:true,addEventListener(){}}:match(q);
            })()""")
            page=ctx.new_page()
            explicit=HTML.replace('<button id="explicit-settings">Настройки</button>',
                                  '<details><summary>Ещё</summary><a href="/account" data-servgo-pwa-settings>Установка и обновления</a></details>')
            page.route("**/studio/chat",lambda route:route.fulfill(status=200,content_type="text/html; charset=utf-8",body=explicit))
            page.goto(f"http://127.0.0.1:{server.server_port}/studio/chat")
            expect(page.locator("html")).to_have_attribute("data-pwa-mode","installed")
            expect(page.locator("dialog.sg-pwa-panel")).to_have_count(0)
            page.get_by_text("Ещё",exact=True).click()
            page.get_by_role("link",name="Установка и обновления").click()
            dialog=page.locator("dialog.sg-pwa-panel")
            expect(dialog).to_be_visible()
            expect(dialog.locator("[data-pwa-summary]")).to_have_text("ServGo установлено")
            expect(dialog.locator("[data-pwa-install]")).not_to_be_visible()
            expect(dialog.locator("[data-pwa-check]")).to_be_enabled()
            expect(dialog.locator("[data-pwa-refresh]")).to_have_text("Обновить страницу")
            assert page.url.endswith("/studio/chat")
            # Confirm is explicit, and the same page receives a fresh GET.
            page.once("dialog",lambda d:d.accept())
            with page.expect_navigation():
                dialog.locator("[data-pwa-refresh]").click()
            assert page.url.endswith("/studio/chat")
            expect(page.locator("dialog.sg-pwa-panel")).to_have_count(0)
            ctx.close()
            # Real built React home: early prompt, single inline offer, no modal on arrival,
            # dismissal survives a full reload; appinstall state hides the offer.
            ctx = browser.new_context(viewport={"width":390,"height":780}, has_touch=True, is_mobile=True)
            ctx.add_init_script("""(() => {
              const target = new EventTarget();
              target.controller = {};
              target.register = async () => ({update:async()=>{}});
              Object.defineProperty(navigator,'serviceWorker',{value:target});
            })()""")
            page = ctx.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.wait_for_function("!!window.ServGoPWA")
            def dispatch_install():
                page.evaluate("""() => {
                  const e = new Event('beforeinstallprompt',{cancelable:true});
                  e.prompt=async()=>{window.prompted=true};
                  e.userChoice=Promise.resolve({outcome:'dismissed'});
                  dispatchEvent(e);
                  if(!e.defaultPrevented)throw Error('early prompt not captured');
                }""")
            dispatch_install()
            offer = page.locator(".sg-pwa-notice")
            expect(offer).to_be_visible(timeout=15000)
            expect(page.locator("dialog.sg-pwa-panel")).to_have_count(0)
            expect(offer.get_by_role("button", name="Установить приложение")).to_be_visible()
            offer.get_by_role("button", name="Не сейчас").click()
            expect(offer).to_have_count(0)
            page.reload()
            page.wait_for_function("!!window.ServGoPWA")
            dispatch_install()
            expect(page.get_by_role("heading", name="Онлайн-запись на услуги")).to_be_visible(timeout=15000)
            expect(offer).to_have_count(0)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
