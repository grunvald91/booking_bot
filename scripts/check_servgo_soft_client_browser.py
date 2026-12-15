"""Real Chromium geometry and booking selection, against loopback fixtures only."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from playwright.sync_api import sync_playwright
from check_servgo_offline_pwa_browser import Handler, DIST, BUSINESS_DETAIL

SIZES = ((320, 600), (360, 800), (390, 844), (430, 900), (768, 900), (1280, 900))


def geometry(page, screen, width, theme):
    data = page.evaluate("""() => {
      const root=document.querySelector('.bf-soft-booking');
      const screen=root.querySelector('.bf-screen'), inner=screen.querySelector('.bf-inner');
      const bar=screen.querySelector('.bf-bottombar'), primary=bar.querySelector('.bf-primary');
      const rect=e=>e.getBoundingClientRect(), r=rect(primary);
      const innerRect=rect(inner), barRect=rect(bar);
      const boxes=[...screen.querySelectorAll('.bf-monthnav button,.bf-time,.bf-back,.bf-review-edit,.bf-input,.bf-switch')].filter(e=>e.getBoundingClientRect().width>0).map(e=>({cls:e.className,w:rect(e).width,h:rect(e).height}));
      const days=[...screen.querySelectorAll('.bf-day:not(:disabled)')].map(e=>({w:rect(e).width,h:rect(e).height}));
      const grid=screen.querySelector('.bf-cal-grid');
      return {theme:document.documentElement.dataset.theme, bg:getComputedStyle(root).getPropertyValue('--bf-soft-bg').trim(),
        overflow:inner.scrollWidth>inner.clientWidth+1, screenOverflow:screen.scrollWidth>screen.clientWidth+1,
        primary:{left:r.left,right:r.right,top:r.top,bottom:r.bottom,h:r.height}, barBottom:barRect.bottom,
        innerHeight:innerRect.height, boxes,days,dayColumn:grid?rect(grid).width/7:0};
    }""")
    assert data["theme"] == theme and data["bg"] == ("#101620" if theme == "dark" else "#f2f2f7"), data
    assert not data["overflow"] and not data["screenOverflow"], (screen,width,data)
    primary = data["primary"]
    assert primary["left"] >= -1 and primary["right"] <= width+1 and primary["h"] >= 47.5, (screen,width,data)
    assert primary["top"] >= 0 and primary["bottom"] <= min(page.viewport_size["height"]+1,data["barBottom"]+1), (screen,width,data)
    assert data["innerHeight"] > 0, (screen,width,data)
    assert all(b["h"] >= 43.5 and b["w"] >= 43.5 for b in data["boxes"]), (screen,width,data)
    # Seven calendar columns cannot each be 44px wide on a 320px screen.
    # Preserve the full available column width, nonoverlapping, and 44px height.
    assert all(d["h"] >= 43.5 and d["w"] >= min(44,data["dayColumn"])-1 for d in data["days"]), (width,data)
    return data


def main():
    if not (DIST / "index.html").is_file():
        raise RuntimeError("Build frontend first")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    screenshots=Path("artifacts/servgo-soft-client")
    screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch()
            for theme in ("light","dark"):
                context=browser.new_context(viewport={"width":390,"height":844}, service_workers="block", reduced_motion="reduce")
                context.add_init_script(f"localStorage.setItem('servgo-theme', {json.dumps(theme)})")
                page=context.new_page()
                errors=[]
                writes=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.on("request",lambda r: writes.append(r.url) if r.method in ("POST","PUT","PATCH","DELETE") and "/api/" in r.url and "booking" in r.url else None)
                page.route("**/api/businesses/1",lambda r: r.fulfill(json={
                    **BUSINESS_DETAIL, "legal_documents_enabled":True,
                    "cancellation_policy_text":"Условия отмены: предупредите заранее.",
                }))
                page.goto(url+"/book/1?service=11&seo_ref=source.signature",wait_until="domcontentloaded")
                page.locator(".bf-soft-booking .bf-screen--calendar").wait_for(timeout=15000)
                page.locator(".bf-day:not([disabled])").first.click()
                page.locator(".bf-time").first.wait_for(timeout=10000)
                for width,height in SIZES:
                    page.set_viewport_size({"width":width,"height":height})
                    geometry(page,"calendar",width,theme)
                    if width in (320,390,1280):
                        page.screenshot(path=str(screenshots/f"calendar-{theme}-{width}.png"))
                page.set_viewport_size({"width":390,"height":844})
                page.locator(".bf-time").first.click()
                page.locator(".bf-screen--review").wait_for(timeout=10000)
                page.locator(".bf-legal input").first.wait_for(timeout=10000)
                assert page.locator(".bf-legal input").count() == 2
                assert not page.locator(".bf-legal input").first.is_checked()
                assert not page.locator(".bf-legal input").nth(1).is_checked()
                for width,height in SIZES:
                    page.set_viewport_size({"width":width,"height":height})
                    geometry(page,"review",width,theme)
                    if width in (320,390,1280):
                        page.screenshot(path=str(screenshots/f"review-{theme}-{width}.png"))
                page.evaluate("""() => {
                    window.history.pushState({},'', '/book/1?service=12&seo_ref=source.signature');
                    window.dispatchEvent(new PopStateEvent('popstate',{state:window.history.state}));
                }""")
                page.locator(".bf-screen--calendar").wait_for(timeout=15000)
                page.get_by_text("Диагностика 12",exact=False).first.wait_for(timeout=15000)
                assert page.locator(".bf-day[aria-pressed=true]").count()==0
                # Audit customer routes with the same isolated fixtures.
                page.route("**/api/businesses", lambda r: r.fulfill(json=[
                    {"id": 1, "name": "Тестовая компания с длинным названием", "business_type": "salon",
                     "address": "Длинный адрес для проверки переноса строки", "services_count": 2},
                ]))
                page.route("**/api/businesses/1/blog/articles*", lambda r: r.fulfill(json={"articles": []}))
                page.route("**/api/auth/email/account", lambda r: r.fulfill(json={
                    "email": "long-fixture-address@example.invalid", "available": True,
                    "telegram": None, "telegram_link_available": False,
                }))
                page.route("**/api/master/me", lambda r: r.fulfill(json={"employees": []}))
                page.add_init_script("""
                    localStorage.setItem('token','servgo-browser-offline-fixture');
                    localStorage.setItem('userRole','client');
                    localStorage.setItem('userName','Тестовый пользователь');
                """)
                for route, ready, controls in (
                    ("/", ".bf-biz[href='/business/1']", ".bf-user, .bf-biz, .bf-tab, .bf-chip"),
                    ("/business/1", ".bf-screen--business .bf-bottombar .bf-primary", ".bf-user, .bf-bottombar a"),
                    ("/my", ".bf-shell-page .ds-card .row-title", ".bf-user, .bf-tab, .ds-card button.ds-sub"),
                    ("/account", ".bf-account-card strong", ".bf-user, .bf-account-row"),
                ):
                    page.set_viewport_size({"width":390,"height":844})
                    page.goto(url+route, wait_until="domcontentloaded")
                    page.locator(ready).first.wait_for(timeout=15000)
                    for width,height in SIZES:
                        page.set_viewport_size({"width":width,"height":height})
                        layout=page.evaluate("""selector => {
                          const root=document.querySelector('.bf-soft-client');
                          const frame=root.querySelector('.bf-device');
                          const inner=root.querySelector('.bf-inner');
                          const header=root.querySelector('.bf-topbar');
                          const boxes=[...root.querySelectorAll(selector)].map(e=>e.getBoundingClientRect()).filter(r=>r.width>0&&r.height>0);
                          return {theme:document.documentElement.dataset.theme,
                            bg:getComputedStyle(root).getPropertyValue('--bf-soft-bg').trim(),
                            air:getComputedStyle(document.documentElement).getPropertyValue('--s-bg').trim(),
                            overflow:frame.scrollWidth>frame.clientWidth+1||inner.scrollWidth>inner.clientWidth+1||header.scrollWidth>header.clientWidth+1,
                            boxes:boxes.map(r=>[r.width,r.height,r.left,r.right])};
                        }""", controls)
                        assert layout["theme"]==theme and layout["bg"]==("#101620" if theme=="dark" else "#f2f2f7"), layout
                        assert layout["air"] in (("#111a29",) if theme=="dark" else ("#fff","#ffffff")), layout
                        assert not layout["overflow"], (route,width,layout)
                        assert layout["boxes"] and all(w>=43.5 and h>=43.5 and left>=-1 and right<=width+1 for w,h,left,right in layout["boxes"]), (route,width,layout)
                        if width in (320,390,1280):
                            page.screenshot(path=str(screenshots/f"client-{route.strip('/').replace('/','-') or 'home'}-{theme}-{width}.png"))
                assert not writes, writes
                assert not errors, errors
                context.close()
            browser.close()
        print("SERVGO_SOFT_CLIENT_BOOKING_OK")
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    main()
