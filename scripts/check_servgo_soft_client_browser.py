"""Real Chromium geometry and booking selection, against loopback fixtures only."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from playwright.sync_api import expect, sync_playwright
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
                # Desktop hides the mobile trail. Assert the visible selected
                # service in the desktop summary, then in the mobile calendar.
                desktop_service = page.locator(".bf-aside .bf-aside-row.is-set .bf-aside-value").filter(has_text="Диагностика 12")
                expect(desktop_service).to_be_visible(timeout=15000)
                expect(desktop_service).to_have_text("Диагностика 12")
                page.set_viewport_size({"width":390,"height":844})
                mobile_service = page.locator(".bf-screen--calendar .bf-stage-detail")
                expect(mobile_service).to_be_visible()
                expect(mobile_service).to_contain_text("Диагностика 12")
                expect(mobile_service).not_to_contain_text("Диагностика 11")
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
                            tokens:Object.fromEntries(['--s-text-2','--s-line','--s-line-2','--s-accent','--s-accent-press'].map(k=>[k,getComputedStyle(root).getPropertyValue(k).trim()])),
                            air:getComputedStyle(document.documentElement).getPropertyValue('--s-bg').trim(),
                            overflow:frame.scrollWidth>frame.clientWidth+1||inner.scrollWidth>inner.clientWidth+1||header.scrollWidth>header.clientWidth+1,
                            boxes:boxes.map(r=>[r.width,r.height,r.left,r.right])};
                        }""", controls)
                        assert layout["theme"]==theme and layout["bg"]==("#101620" if theme=="dark" else "#f2f2f7"), layout
                        assert layout["air"] in (("#111a29",) if theme=="dark" else ("#fff","#ffffff")), layout
                        expected_tokens = (
                            ("#d3dce9","#303b4b","#3c485b","#91bfff","#a2c6ff") if theme=="dark"
                            else ("#424854","#e5e5ec","#d7d9e2","#1764d5","#1255bb")
                        )
                        assert tuple(layout["tokens"].values()) == expected_tokens, (route,theme,layout["tokens"])
                        assert not layout["overflow"], (route,width,layout)
                        assert layout["boxes"] and all(w>=43.5 and h>=43.5 and left>=-1 and right<=width+1 for w,h,left,right in layout["boxes"]), (route,width,layout)
                        if width in (320,390,1280):
                            page.screenshot(path=str(screenshots/f"client-{route.strip('/').replace('/','-') or 'home'}-{theme}-{width}.png"))
                # Read-only fixtures for remaining client routes; no actual messages,
                # purchases, receipts or provider OAuth requests.
                page.route("**/api/ai/history?*", lambda r: r.fulfill(json={
                    "mode":"ai","messages":[{"id":"fixture-1","role":"ai","text":"Тестовый ответ помощника с длинной строкой для проверки переноса."}],
                }))
                page.route("**/api/subscriptions?*", lambda r: r.fulfill(json=[
                    {"id":91,"name":"Тестовый абонемент с длинным названием","price":15000,"validity_days":30,
                     "sessions_count":10,"services":[{"id":11,"name":"Тестовая услуга","quantity":10}]}
                ]))
                page.route("**/api/my/subscriptions",lambda r:r.fulfill(json=[]))
                page.route("**/api/bookings/by-token/soft-fixture",lambda r:r.fulfill(json={
                    "notify_token":"soft-fixture","business_name":"Тестовая компания с длинным названием",
                    "status":"pending_prepayment","date":"2099-12-01","time":"12:30","duration_minutes":60,
                    "services":[{"name":"Тестовая услуга с длинным названием","is_additional":False}],
                    "total_price":1500,"prepayment_enabled":True,"prepayment_amount":500,
                    "require_receipt_for_prepayment":True,"payment_details":"Тестовые реквизиты",
                }))
                for route, ready, controls in (
                    ("/chat?business_id=1", ".bf-chat-input", ".bf-user, .bf-chat-input button, .bf-chat-links button, .bf-chat-links a"),
                    ("/subscriptions?business_id=1", ".ds-seg--full", ".bf-user, .ds-seg button, .ds-card .ds-btn"),
                    ("/b/soft-fixture", ".ds-card input[type=file]", ".bf-user, .ds-card .ds-btn"),
                    ("/legal/terms/1", ".bf-shell-page .ds-card", ".bf-user, .bf-tab"),
                ):
                    page.set_viewport_size({"width":390,"height":844})
                    page.goto(url+route, wait_until="domcontentloaded")
                    page.locator(ready).first.wait_for(timeout=15000)
                    for width,height in SIZES:
                        page.set_viewport_size({"width":width,"height":height})
                        layout=page.evaluate("""selector => {
                          const root=document.querySelector('.bf-soft-client');
                          const frame=root.querySelector('.bf-device'), inner=root.querySelector('.bf-inner'), header=root.querySelector('.bf-topbar');
                          const boxes=[...root.querySelectorAll(selector)].map(e=>e.getBoundingClientRect()).filter(r=>r.width>0&&r.height>0);
                          return {theme:document.documentElement.dataset.theme,
                            overflow:frame.scrollWidth>frame.clientWidth+1||inner.scrollWidth>inner.clientWidth+1||header.scrollWidth>header.clientWidth+1,
                            boxes:boxes.map(r=>[r.width,r.height,r.left,r.right])};
                        }""", controls)
                        assert layout["theme"]==theme and not layout["overflow"], (route,width,layout)
                        assert layout["boxes"] and all(w>=43.5 and h>=43.5 and left>=-1 and right<=width+1 for w,h,left,right in layout["boxes"]), (route,width,layout)
                        if width in (320,390,1280):
                            page.screenshot(path=str(screenshots/f"client-{route.split('?')[0].strip('/').replace('/','-')}-{theme}-{width}.png"))
                    if route.startswith("/legal/"):
                        paragraphs=page.locator(".bf-shell-page .ds-card p.ds-sub")
                        assert paragraphs.count()>0
                        for paragraph in paragraphs.all():
                            assert paragraph.evaluate("(el)=>parseFloat(getComputedStyle(el).fontSize)")>=14
                    if route.startswith("/b/"):
                        assert page.get_by_role("button",name="Оплата отправлена ✓").is_disabled()
                assert not writes, writes
                assert not errors, errors
                context.close()
                # Public login is tested without any stored identity. Existing login
                # smoke independently checks email, phone OTP and provider links.
                guest=browser.new_context(viewport={"width":390,"height":844},service_workers="block",reduced_motion="reduce")
                guest.add_init_script(f"localStorage.setItem('servgo-theme', {json.dumps(theme)})")
                login=guest.new_page()
                login.goto(url+"/login",wait_until="domcontentloaded")
                login.locator(".bf-soft-client .sg-login__method").first.wait_for(timeout=15000)
                expect(login.locator(".sg-login__provider")).to_have_count(2, timeout=15000)
                for width,height in SIZES:
                    login.set_viewport_size({"width":width,"height":height})
                    result=login.evaluate("""() => {
                      const root=document.querySelector('.bf-soft-client'), panel=root.querySelector('.sg-login');
                      const r=panel.getBoundingClientRect(), controls=[...panel.querySelectorAll('.sg-login__method,.sg-login__provider')].map(e=>e.getBoundingClientRect());
                      return {theme:document.documentElement.dataset.theme, left:r.left,right:r.right,
                        width:r.width, controls:controls.map(c=>[c.width,c.height,c.left,c.right])};
                    }""")
                    assert result["theme"]==theme and result["left"]>=-1 and result["right"]<=width+1, (width,result)
                    assert len(result["controls"])==5 and all(w>=44 and h>=43.5 and left>=-1 and right<=width+1 for w,h,left,right in result["controls"]), (width,result)
                    if width in (320,390,1280):
                        login.screenshot(path=str(screenshots/f"login-{theme}-{width}.png"))
                guest.close()
            browser.close()
        print("SERVGO_SOFT_CLIENT_BOOKING_OK")
    finally:
        server.shutdown()
        server.server_close()


if __name__=="__main__":
    main()
