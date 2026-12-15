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
                assert not errors, errors
                ctx.close()
            browser.close()
        print("SERVGO_SOFT_ADMIN_BROWSER_OK")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
