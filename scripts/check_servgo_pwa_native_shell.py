"""Verify the actual built SPA and the shared native keyboard contract on loopback.
No production traffic, real accounts, or actual mobile keyboard simulation claim.
"""
from http.server import ThreadingHTTPServer
import threading
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from check_servgo_login_viewports import Handler

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "pwa-native"
FIXTURE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="stylesheet" href="/pwa-controls.css"><script defer src="/pwa-core.js"></script>
<style>.bf-root{position:fixed;inset:0;display:flex;flex-direction:column}.bf-tabbar{height:60px}</style>
</head><body><div class="bf-root"><input aria-label="Текст" id="edit"><div class="bf-inner">Текст</div>
<nav class="bf-tabbar">Разделы</nav></div></body></html>"""


def native_context(browser, width, height):
    context = browser.new_context(viewport={"width":width,"height":height}, has_touch=True,
                                  is_mobile=True, reduced_motion="reduce", service_workers="block")
    context.add_init_script("""(() => {
      const match = window.matchMedia.bind(window);
      window.matchMedia = q => q === '(display-mode: standalone)'
        ? {matches:true,addEventListener(){},removeEventListener(){}} : match(q);
      localStorage.setItem('servgo-theme','dark');
    })()""")
    return context


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width,height in [(320,700),(390,844),(844,390)]:
                ctx = native_context(browser,width,height)
                page = ctx.new_page()
                # Home expects an array; the shared auth test handler returns other API mocks.
                page.route("**/api/businesses",lambda route:route.fulfill(status=200,content_type="application/json",body="[]"))
                page.goto(origin+"/")
                expect(page.locator("html")).to_have_attribute("data-pwa-mode","installed")
                expect(page.locator("body > .bf-root")).to_have_count(1)
                expect(page.locator(".servgo-shell-header,.servgo-shell-bottom")).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=str(OUT/f"home-{width}x{height}.png"))
                page.goto(origin+"/login")
                expect(page.locator("body > .bf-root")).to_have_count(1)
                expect(page.locator(".servgo-shell-header,.servgo-shell-bottom")).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=str(OUT/f"login-{width}x{height}.png"))
                ctx.close()
            ctx = native_context(browser,390,844)
            ctx.add_init_script("""(() => {
              const vv = new EventTarget();
              Object.assign(vv,{height:844,offsetTop:0,scale:1});
              Object.defineProperty(window,'visualViewport',{value:vv});
              window.testViewport=vv;
            })()""")
            page = ctx.new_page()
            page.route("**/native-fixture",lambda route:route.fulfill(status=200,content_type="text/html; charset=utf-8",body=FIXTURE))
            page.goto(origin+"/native-fixture")
            page.locator("#edit").focus()
            page.evaluate("testViewport.height=500;testViewport.dispatchEvent(new Event('resize'))")
            expect(page.locator("html")).to_have_attribute("data-sg-keyboard","open")
            expect(page.locator(".bf-tabbar")).not_to_be_visible()
            assert page.locator(".bf-root").bounding_box()["height"] <= 501
            page.locator("#edit").fill("Несохранённый текст")
            page.evaluate("testViewport.scale=1.5;testViewport.dispatchEvent(new Event('resize'))")
            expect(page.locator("html")).not_to_have_attribute("data-sg-keyboard","open")
            expect(page.locator(".bf-tabbar")).to_be_visible()
            page.evaluate("testViewport.scale=1;testViewport.dispatchEvent(new Event('resize'))")
            expect(page.locator("html")).to_have_attribute("data-sg-keyboard","open")
            page.locator("#edit").blur()
            expect(page.locator("html")).not_to_have_attribute("data-sg-keyboard","open")
            expect(page.locator("#edit")).to_have_value("Несохранённый текст")
            ctx.close()
            browser.close()
            print("PWA_NATIVE_SHELL=PASS",flush=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    main()
