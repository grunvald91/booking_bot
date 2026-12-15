"""Chromium check for scoped Soft on the built admin dashboard, no production data."""
from datetime import datetime
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from playwright.sync_api import sync_playwright
from check_servgo_offline_pwa_browser import Handler, DIST


def main():
    if not (DIST / "index.html").is_file():
        raise RuntimeError("Build frontend before running admin Soft smoke")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    screenshots = Path("artifacts/servgo-soft-admin")
    screenshots.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for theme in ("light", "dark"):
                ctx = browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
                ctx.add_init_script(f"""
                    localStorage.setItem('token','owner-fixture-token');
                    localStorage.setItem('userRole','owner');
                    localStorage.setItem('servgoUserId','1');
                    localStorage.setItem('adminBusinessId','1');
                    localStorage.setItem('servgo-theme', {json.dumps(theme)});
                """)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.route("**/api/admin/businesses", lambda r: r.fulfill(json=[
                    {"id": 1, "name": "Тестовая компания с длинным названием", "business_type": "salon", "is_active": True, "photos": '["fixture"]'},
                    {"id": 2, "name": "Другой бизнес", "business_type": "salon", "is_active": True},
                ]))
                # Normal-state screenshots must use a valid attention response.
                # Production error handling is unchanged; do not hide the warning with CSS.
                page.route("**/api/admin/prepayments/attention", lambda r: r.fulfill(json={"count": 0, "first": None}))
                page.route("**/api/admin/dashboard", lambda r: r.fulfill(json={
                    "today_bookings": 123, "total_revenue": 1234567, "confirmed_count": 12, "pending_count": 4,
                }))
                page.route("**/api/admin/bookings?*", lambda r: r.fulfill(json=[
                    {"id": 1, "date": datetime.now().date().isoformat(), "time": "23:59", "service_duration": 60,
                     "status": "pending", "client_name": "Тестовый клиент с длинным именем", "service_name": "Тестовая услуга"},
                ]))
                page.route("**/api/telegram-photo/fixture", lambda r: r.fulfill(
                    content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72"><rect width="72" height="72" fill="#ccc"/></svg>'))
                page.goto(url + "/admin", wait_until="domcontentloaded")
                page.locator(".ds-soft-admin .dash-stat").first.wait_for(timeout=15000)
                page.locator(".ds-biz-select").wait_for(timeout=15000)
                page.locator(".dash-photo-delete").first.wait_for(timeout=15000)
                page.locator(".dash-status-word").first.wait_for(timeout=15000)
                for width, height in ((320, 600), (360, 800), (390, 844), (430, 900), (768, 900), (1280, 900)):
                    page.set_viewport_size({"width": width, "height": height})
                    result = page.evaluate("""() => {
                      const root=document.querySelector('.ds-soft-admin'), css=getComputedStyle(root);
                      const q=s=>root.querySelector(s), rect=s=>q(s).getBoundingClientRect();
                      const del=rect('.dash-photo-delete'), biz=rect('.ds-biz-select');
                      return {theme:root.dataset.theme, bg:css.getPropertyValue('--s-bg').trim(),
                        air:getComputedStyle(document.documentElement).getPropertyValue('--s-bg').trim(),
                        overflow:root.scrollWidth>innerWidth+1,
                        contentOverflow:q('.ds-shell-content').scrollWidth>q('.ds-shell-content').clientWidth+1,
                        deleteWidth:del.width,deleteHeight:del.height,bizHeight:biz.height,
                        arrow:getComputedStyle(q('.ds-biz-select > svg')).width,
                        status:getComputedStyle(q('.dash-status-word')).display};
                    }""")
                    assert result["theme"] == theme, result
                    assert result["bg"] == ("#101620" if theme == "dark" else "#f2f2f7"), result
                    # Vite may minify #ffffff to the equivalent #fff.
                    air = result["air"].lower()
                    if len(air) == 4 and air.startswith("#"):
                        air = "#" + "".join(channel * 2 for channel in air[1:])
                    assert air == ("#111a29" if theme == "dark" else "#ffffff"), result
                    assert not result["overflow"] and not result["contentOverflow"], (width, result)
                    assert result["deleteWidth"] >= 44 and result["deleteHeight"] >= 44 and result["bizHeight"] >= 44, (width, result)
                    assert result["arrow"] == "14px" and result["status"] != "none", (width, result)
                    if width == 390:
                        page.get_by_role("button", name="Ещё", exact=True).click()
                        dialog = page.get_by_role("dialog", name="Все разделы")
                        dialog.wait_for()
                        close = dialog.get_by_role("button", name="Закрыть")
                        assert close.bounding_box()["height"] >= 44
                        close.click()
                        page.screenshot(path=str(screenshots / f"admin-{theme}-{width}.png"))
                    if width == 1280:
                        page.screenshot(path=str(screenshots / f"admin-{theme}-{width}.png"))
                # Actual admin routes, synthetic API fixtures only. Do not write bookings/settings.
                page.route("**/api/admin/businesses/1/services", lambda r: r.fulfill(json=[
                    {"id": 11, "name": "Услуга с длинным названием для проверки", "description": "Описание услуги", "price": 1234567,
                     "duration_minutes": 60, "is_active": True, "is_additional": False, "pricing_type": "fixed"},
                    {"id": 12, "name": "Неактивная услуга", "price": 500, "duration_minutes": 30, "is_active": False, "is_additional": False},
                ]))
                page.route("**/api/admin/businesses/1/employees*", lambda r: r.fulfill(json=[
                    {"id": 21, "name": "Мастер с длинным именем для проверки", "role": "master", "is_active": True,
                     "specialization": "Длинное название специализации"},
                    {"id": 22, "name": "Неактивный мастер", "role": "master", "is_active": False},
                ]))
                page.route("**/api/admin/businesses/1/detail", lambda r: r.fulfill(json={
                    "id": 1, "name": "Тестовая компания", "business_type": "salon", "allow_multiple_services": False,
                    "working_hours_start": "09:00", "working_hours_end": "18:00",
                }))
                page.route("**/api/admin/businesses/1/contacts?*", lambda r: r.fulfill(json={
                    "items": [{"key": "m:1", "name": "Тестовый клиент с длинным именем", "stage": "active",
                               "phone": "+70000000000", "bookings_count": 1}], "total": 1, "page": 1, "page_size": 50,
                }))
                page.route("**/api/admin/analytics/1/overview?*", lambda r: r.fulfill(json={
                    "kpis": {"revenue": 1234567, "revenue_prev": 1000000, "bookings": 24, "bookings_prev": 20,
                             "avg_check": 51440, "avg_check_prev": 50000, "load_percent": 45, "load_percent_prev": 40},
                    "daily": [], "top_services": [], "top_employees": [],
                }))
                for suffix, ready, controls in (
                    ("services", ".soft-catalog-row", ".soft-catalog-actions button, .ds-toggle-row > .ds-toggle"),
                    ("employees", ".soft-employee-row", ".soft-catalog-actions button, .soft-employee-meta button"),
                    ("contacts", ".crm-contact-row", ".crm-add, .crm-filters button"),
                    ("analytics", ".soft-kpi-card", ".ds-seg--full button"),
                    ("settings", ".soft-settings-toggle", ".soft-settings-toggle, .ds-toggle-row > .ds-toggle, .soft-settings-flow-grid button"),
                ):
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.goto(url + "/admin/" + suffix, wait_until="domcontentloaded")
                    page.locator(ready).first.wait_for(timeout=15000)
                    for width, height in ((320, 600), (360, 800), (390, 844), (430, 900), (768, 900), (1280, 900)):
                        page.set_viewport_size({"width": width, "height": height})
                        geometry = page.evaluate("""selector => {
                          const root = document.querySelector('.ds-soft-admin');
                          const scroller = root.querySelector('.ds-shell-content');
                          const targets = [...root.querySelectorAll(selector)].map(e=>e.getBoundingClientRect()).filter(r=>r.width>0 && r.height>0);
                          const bounds = scroller.getBoundingClientRect();
                          const overflow = scroller.scrollWidth>scroller.clientWidth+1;
                          const offenders = overflow ? [...scroller.querySelectorAll('*')].filter(e=>{
                            const r=e.getBoundingClientRect();
                            return r.width>0 && r.right>bounds.right+1 && getComputedStyle(e).position!=='fixed';
                          }).slice(0,12).map(e=>({tag:e.tagName,cls:typeof e.className==='string'?e.className:'',width:e.getBoundingClientRect().width,right:e.getBoundingClientRect().right})) : [];
                          const qr = [...root.querySelectorAll('.soft-qr-card')].map(e=>{
                            const r=e.getBoundingClientRect(),image=e.querySelector('.soft-qr-image').getBoundingClientRect();
                            return {left:r.left,top:r.top,width:r.width,right:r.right,imageWidth:image.width,imageHeight:image.height};
                          });
                          return {theme:root.dataset.theme, overflow, offenders, qr,
                            targets:targets.map(r=>[r.width,r.height])};
                        }""", controls)
                        if geometry["overflow"]:
                            page.screenshot(path=str(screenshots / f"overflow-{suffix}-{theme}-{width}.png"))
                        assert geometry["theme"] == theme and not geometry["overflow"], (suffix, width, geometry)
                        if suffix == "settings":
                            qr = geometry["qr"]
                            assert len(qr) == 2, (width, qr)
                            assert all(q["imageWidth"] <= q["width"] and abs(q["imageWidth"]-q["imageHeight"]) <= 1 for q in qr), (width, qr)
                            if width <= 430:
                                assert abs(qr[0]["left"]-qr[1]["left"]) <= 1 and qr[1]["top"] > qr[0]["top"], (width, qr)
                        assert geometry["targets"] and all(w >= 43.5 and h >= 43.5 for w,h in geometry["targets"]), (suffix,width,geometry)
                        if width in (390,1280):
                            page.screenshot(path=str(screenshots / f"{suffix}-{theme}-{width}.png"))
                # The schedule uses its own portal. Keep actual calendar geometry and
                # voice/booking mechanics; test only the shared skin and navigation.
                page.route("**/api/admin/bookings?*", lambda r: r.fulfill(json=[]))
                page.route("**/api/admin/schedule/voice/capability", lambda r: r.fulfill(json={
                    "configured": True, "max_duration_ms": 60000,
                }))
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(url + "/admin/schedule", wait_until="domcontentloaded")
                page.locator(".sched-screen .sched-timeline").wait_for(timeout=15000)
                page.locator(".sched-header .ds-biz-select").wait_for(timeout=15000)
                dock = page.locator(".sched-dock")
                for mode in ("День", "Неделя"):
                    dock.get_by_role("button", name=mode, exact=True).click()
                    page.locator(".sched-timeline").wait_for(timeout=15000)
                    for width, height in ((320, 600), (360, 800), (390, 844), (430, 900), (768, 900), (1280, 900)):
                        page.set_viewport_size({"width": width, "height": height})
                        schedule = page.evaluate("""() => {
                          const root=document.querySelector('.sched-screen'), css=getComputedStyle(root);
                          const q=s=>root.querySelector(s), rect=e=>e.getBoundingClientRect();
                          const header=q('.sched-header'), dock=q('.sched-dock'), grid=q('.sched-scroll');
                          const controls=[...root.querySelectorAll('.sched-header .ds-icon-btn,.sched-header .ds-biz-select,.sched-dock button')].map(rect).filter(r=>r.width>0&&r.height>0);
                          const rows=[...dock.children].map(e=>rect(e).top);
                          return {theme:root.dataset.theme, bg:css.getPropertyValue('--s-bg').trim(),
                            headerOverflow:header.scrollWidth>header.clientWidth+1,
                            dockOverflow:dock.scrollWidth>dock.clientWidth+1,
                            targets:controls.map(r=>[r.width,r.height,r.left,r.right]),
                            calendarHeight:rect(grid).height, rowDelta:Math.max(...rows)-Math.min(...rows)};
                        }""")
                        assert schedule["theme"] == theme and schedule["bg"] == ("#101620" if theme == "dark" else "#f2f2f7"), schedule
                        assert not schedule["headerOverflow"] and not schedule["dockOverflow"], (mode,width,schedule)
                        assert schedule["calendarHeight"] >= 80, (mode,width,schedule)
                        assert schedule["targets"] and all(w>=43.5 and h>=43.5 and left>=-1 and right<=width+1 for w,h,left,right in schedule["targets"]), (mode,width,schedule)
                        if width == 390:
                            assert schedule["rowDelta"] < 12, (mode,width,schedule)
                        if width in (390,1280):
                            page.screenshot(path=str(screenshots / f"schedule-{mode}-{theme}-{width}.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                dock.get_by_role("button", name="Развернуть график", exact=True).click()
                page.locator(".sched-screen.is-focus").wait_for()
                assert not page.locator(".sched-header").count()
                dock.get_by_role("button", name="Свернуть график", exact=True).click()
                page.locator(".sched-header").wait_for()
                assert not errors, errors
                ctx.close()
            browser.close()
        print("SERVGO_SOFT_ADMIN_BROWSER_OK")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
