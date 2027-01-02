"""Real Chromium smoke of the built ServGo PWA with mocked local booking data.

No real users, production API, email or booking changes. Uses only the dist
artifact and a loopback HTTP fixture. Checks cold reload without network.
"""
from __future__ import annotations

from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time

from playwright.sync_api import sync_playwright

DIST = Path(__file__).resolve().parents[1] / "web" / "frontend" / "dist"
SERVICE = "Тестовая услуга для офлайн-режима"
PRIVATE_PATHS = ("/studio/products/pwa-fixture", "/api/owner-mail/workspace")
PRIVATE_MARKER = "SYNTHETIC_PRIVATE_WORKSPACE_FIXTURE"
BUSINESS_DETAIL = {
    "id": 1,
    "name": "Тестовая компания",
    "business_type": "salon",
    "services": [
        {"id": 11, "name": "Диагностика 11", "is_active": True, "is_additional": False, "duration_minutes": 30, "price": 500},
        {"id": 12, "name": "Диагностика 12", "is_active": True, "is_additional": False, "duration_minutes": 30, "price": 700},
    ],
    "employees": [{"id": 21, "name": "Тестовый мастер", "role": "master",
                   "is_active": True, "service_ids": [11, 12]}],
    "booking_flow_order": "service_first",
    "allow_multiple_services": False,
    "legal_documents_enabled": False,
    "prepayment_enabled": False,
}
BOOKINGS = [{
    "id": 910001,
    "business_id": 1,
    "business_name": "Тестовый салон",
    "business_address": "Тестовый адрес",
    "service_id": 1,
    "service_name": SERVICE,
    "employee_id": 1,
    "employee_name": "Тестовый мастер",
    "date": "2099-11-20",
    "time": "15:00",
    "duration_minutes": 60,
    "status": "confirmed",
    "can_cancel": True,
    "can_reschedule": True,
    "price": 1500,
}]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path in PRIVATE_PATHS:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store")
            self.end_headers()
            self.wfile.write(f"<!doctype html><h1>{PRIVATE_MARKER}</h1>".encode())
            return
        if self.path.startswith("/api/my/bookings") and getattr(self.server, "deny_bookings", False):
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b'{"detail":"Fixture access revoked"}')
            return
        if self.path.startswith("/api/admin/prepayments/attention"):
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"detail":"Temporary payment-check failure"}')
            return
        if self.path.startswith("/api/auth/me"):
            gate = getattr(self.server, "auth_me_gate", None)
            if gate is not None:
                gate.wait(12)
        if self.path.startswith("/api/auth/session"):
            cookie = self.headers.get("Cookie", "")
            if "sg_shared=slow" in cookie:
                # Slow-cookie login must not be redirected at the 3s public page deadline.
                time.sleep(4.4)
            elif "sg_shared=ok" not in cookie:
                self.send_response(401)
                self.end_headers()
                return
        if self.path.startswith("/api/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.path.startswith("/api/my/bookings"):
                self.wfile.write(json.dumps(getattr(self.server, 'bookings_fixture', BOOKINGS), ensure_ascii=False).encode())
            elif self.path.startswith("/api/businesses/1/slots"):
                self.wfile.write(b'[{"time":"10:00"},{"time":"11:00"}]')
            elif self.path == "/api/businesses/1":
                self.wfile.write(json.dumps(BUSINESS_DETAIL, ensure_ascii=False).encode())
            elif self.path.startswith("/api/auth/me"):
                self.wfile.write(json.dumps({"id":1,"full_name":"Тестовый пользователь","role":"client"}).encode())
            elif self.path.startswith("/api/auth/session"):
                self.wfile.write(json.dumps({
                    "token": "owner-fixture-token", "role": "owner",
                    "user": {"id": 42, "full_name": "Тестовый владелец"},
                }, ensure_ascii=False).encode())
            elif (self.path.startswith("/api/studio/businesses")
                  or self.path.startswith("/api/admin/businesses")):
                # Business selectors must receive arrays, not the generic '{}'.
                self.wfile.write(b'[]')
            else:
                self.wfile.write(b'{}')
            return
        path = self.path.split("?", 1)[0]
        if path not in ("/",) and not (DIST / path.lstrip("/")).is_file():
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/auth/logout"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "sg_shared=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        self.send_error(404)


def check_admin_voice(p, url):
    """Real browser gesture and MediaRecorder; no external STT or booking writes."""
    import time
    browser = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    try:
        for width, height in ((390, 844), (1280, 900)):
            context = browser.new_context(viewport={"width": width, "height": height},
                                          permissions=["microphone"], service_workers="block", has_touch=width < 500)
            context.add_cookies([{"name": "sg_shared", "value": "ok", "url": url}])
            page = context.new_page()
            page.add_init_script("""
              localStorage.setItem('token','fixture.eyJzdWIiOiIxIn0.signature');
              localStorage.setItem('userRole','owner');
              localStorage.setItem('userName','Тестовый владелец');
              localStorage.setItem('adminBusinessId','1');
            """)
            errors = []
            decodes, audio_posts = [], []
            def local_result(language, samples):
                assert language in ("ru", "en") and samples >= 4800
                decodes.append(language)
                return voice_text
            page.expose_function("localResult", local_result)
            # Use the real recorder, resampling and model assets. Substitute only
            # the worker result, so fixtures can drive complex booking dialogues.
            page.add_init_script("""(() => {
              const WorkerBase = window.Worker;
              window.Worker = class extends WorkerBase {
                postMessage(data, options) {
                  if (data?.type !== 'recognize' || !(data.pcm instanceof Float32Array)) {
                    return super.postMessage(data, options);
                  }
                  window.localResult(data.language, data.pcm.length).then(text =>
                    this.dispatchEvent(new MessageEvent('message', {data:{id:data.id,text}})));
                }
              }
            })()""")
            dispatches = []
            voice_text = 'Запиши, запиши на массаж завтра'
            dispatch_failure = False
            draft_mode = False
            draft_matches = False
            missing_client_mode = False
            direct_mode = False
            direct_price_changed = False
            direct_wrong_slot = False
            direct_duplicate_contact = False
            structured_mode = False
            catalogue_mode = False
            capability_max_ms = 60000
            lose_confirmation = False
            receipt_available = False
            not_accepted = False
            preview = {"business_id":1,"timezone":"Europe/Moscow","expires_at":int(time.time())+600,
                       "operation_ref":"sealed_test_ref","business_name":"Салон","contact_key":"m:3",
                       "client_name":"Марина","phone_hint":"•••• 0001","service_id":11,"service_name":"Массаж",
                       "resource_id":22,"resource_name":"Алексей","day":"2099-12-01","time":"12:30","duration_minutes":60,"price":1500}
            receipt = {"business_id":1,"booking_id":123,"request_id":"b"*32,"created":True}
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def api(route):
                request = route.request
                path = request.url.split("?", 1)[0].split("/api/", 1)[1]
                if path == "admin/businesses":
                    route.fulfill(json=[{"id": 1, "name": "Салон", "business_type": "salon", "is_active": True}])
                elif path == "admin/businesses/1/services":
                    route.fulfill(json=BUSINESS_DETAIL["services"])
                elif path == "admin/businesses/1/employees":
                    route.fulfill(json=BUSINESS_DETAIL["employees"] + [{"id": 22, "name": "Алексей", "role": "master", "is_active": True, "service_ids": [11, 12]}])
                elif path == "admin/bookings" and request.method == "GET":
                    route.fulfill(json=[])
                elif path == "admin/schedule/voice/capability":
                    route.fulfill(json={"configured": True, "max_duration_ms": capability_max_ms})
                elif path == "admin/schedule/voice/dictate":
                    audio_posts.append(path)
                    route.abort()
                elif path == "admin/schedule/dispatch/messages":
                    body = request.post_data_json
                    dispatches.append(("message", body))
                    if body.get("text") in ("Запиши Марину к Александру на массаж завтра в три.", "К Петрову в 15."):
                        amended = body["text"].startswith("К Петрову")
                        params = {"client_name":"Марина", "service_id":"11", "day":"2099-12-01"}
                        if amended:
                            params.update(resource_id="23", time="15:00")
                        route.fulfill(json={"messages":[{"id":"names-"+str(len(dispatches)), "seq":2,
                            "role":"assistant", "intent":"execute", "blocks":[{"type":"admin_booking_draft",
                            "params":params, "contacts":[], "services":[{"id":11, "name":"Массаж"}],
                            "resources":[{"id":22,"name":"Александр Иванов"},{"id":23,"name":"Александр Петров"}],
                            "missing":["contact_key"] if amended else ["contact_key","resource_id","time"],
                            "availability":"available" if amended else "incomplete", "suggested_times":[]}]}]})
                        return
                    if dispatch_failure:
                        route.fulfill(json={"messages": [{"id": "failed", "seq": 2, "role": "assistant", "intent": "failed", "text": "Диспетчер недоступен", "blocks": [{"type": "text", "text": "Диспетчер недоступен"}]}]})
                        return
                    if catalogue_mode:
                        route.fulfill(json={"messages":[{"id":"catalogue","seq":2,"role":"assistant","intent":"execute","blocks":[
                            {"type":"table","columns":["Услуга","Длительность","Цена по каталогу"],"rows":[["Массаж","60 мин","1500 ₽"],["Стрижка","30 мин","900 ₽"]]},
                            {"type":"chips","items":[{"label":"Выбрать: Массаж","capability":"find_booking_options","params":{"service_id":"11","day":"2099-12-01"}},
                                                     {"label":"Выбрать: Стрижка","capability":"find_booking_options","params":{"service_id":"12","day":"2099-12-01"}}]},
                            {"type":"chips","items":[{"label":"Завтра","capability":"find_booking_options","params":{"relative_day":"tomorrow"}}]}]}]})
                        return
                    if direct_mode:
                        chip = body.get("chip") or {}
                        params = {"service_id":"11","resource_id":"22","service_query":"Замена масла",
                                  "resource_query":"Илья","day":"2099-12-01","time":"09:15", **(chip.get("params") or {})}
                        if chip.get("capability") == "create_booking":
                            route.fulfill(json={"messages":[{"id":"direct-preview","seq":3,"role":"assistant","intent":"execute",
                                "blocks":[{"type":"confirm","confirmation_id":"d"*32,"revision":0,"title":"Новая запись",
                                    "details":[],"confirm_label":"Записать клиента","state":"pending","paid":False,
                                    "booking_operation":"prepare_booking","booking_preview":{
                                        **preview,"operation_ref":"direct_test_ref","expires_at":int(time.time())+600,
                                        "client_name":"Александр","phone_hint":"•••• 4567","service_name":"Замена масла",
                                        "resource_name":"Илья","time":"09:30" if direct_wrong_slot else "09:15","duration_minutes":30,
                                        "price":1200 if direct_price_changed else 1000}}]}]})
                            return
                        selected = bool(params.get("contact_key"))
                        blocks = [{"type":"admin_booking_draft","params":params,
                            "contacts":[{"key":"m:3","name":"Александр","phone_hint":"•••• 4567"}] if selected else [],
                            "services":[{"id":11,"name":"Замена масла","duration_minutes":30,"price_estimate":1000}],
                            "resources":[{"id":22,"name":"Илья"}],"missing":[] if selected else ["contact_key"],
                            "availability":"available","suggested_times":[]}]
                        if selected:
                            blocks.append({"type":"chips","items":[{"label":"Проверить время и подготовить запись","capability":"create_booking",
                                "params":{k:params[k] for k in ("contact_key","service_id","resource_id","day","time")}}]})
                        route.fulfill(json={"messages":[{"id":"direct-draft-"+str(len(dispatches)),"seq":2,
                            "role":"assistant","intent":"execute","blocks":blocks}]})
                        return
                    if structured_mode:
                        route.fulfill(json={"messages":[{"id":"mcp-card","seq":2,"role":"assistant","intent":"execute",
                            "blocks":[{"type":"confirm","confirmation_id":"c"*32,"revision":0,"title":"Новая запись",
                                "details":[],"confirm_label":"Записать клиента","state":"pending","paid":False,
                                "booking_operation":"prepare_booking","booking_preview":preview}]}]})
                        return
                    if missing_client_mode:
                        chip = body.get("chip") or {}
                        params = {"service_id":"11","resource_id":"22","service_query":"Замена масла",
                                  "resource_query":"Илья","day":"2099-12-01","time":"09:15", **(chip.get("params") or {})}
                        if body.get("text") == "Александр":
                            params["client_name"] = "Александр"
                        contacts = [{"key":"m:3","name":"Александр","phone_hint":"•••• 0001"}] if params.get("client_name") else []
                        route.fulfill(json={"messages":[{"id":"partial-"+str(len(dispatches)), "seq":2,
                            "role":"assistant","intent":"execute","blocks":[{"type":"admin_booking_draft","params":params,
                            "contacts":contacts,"services":[{"id":11,"name":"Замена масла"}],"resources":[{"id":22,"name":"Илья"}],
                            "missing":[] if params.get("contact_key") else ["contact_key"],
                            "availability":"available","suggested_times":[]}]}]})
                        return
                    if draft_mode:
                        chip = body.get("chip") or {}
                        params = {"client_name":"Марина","phone_hint":"0001","resource_id":"22",
                                  "resource_query":"Алексей","day":"2099-12-01","time":"12:00", **(chip.get("params") or {})}
                        route.fulfill(json={"messages":[{"id":"draft-"+str(len(dispatches)), "seq":2,
                            "role":"assistant","text":"Проверьте карточку", "blocks":[{"type":"admin_booking_draft",
                            "params":params,"contacts":[{"key":"m:3","name":"Марина","phone_hint":"•••• 0001"}] if params.get("contact_key") else ([{"key":"m:4","name":"Другой клиент","phone_hint":"•••• 0001"}] if draft_matches else []),
                            "services":[{"id":11,"name":"Диагностика 11"}],"resources":[{"id":22,"name":"Алексей"}],
                            "missing":[k for k in ("contact_key","service_id") if not params.get(k)],
                            "availability":("available" if params.get("time") == "12:30" else "unavailable") if params.get("service_id") else "incomplete",
                            "suggested_times":["11:30","12:30"] if params.get("service_id") else []}]}]})
                        return
                    if body.get("text") == "Запиши на массаж послезавтра":
                        route.fulfill(json={"messages":[{"id":"test-card","seq":2,"role":"assistant",
                            "intent":"execute","blocks":[{"type":"confirm","confirmation_id":"a"*32,
                            "revision":1,"title":"Создать запись клиента?","details":["Клиент: Тестовый клиент",
                            "Услуга: Массаж","Мастер: Тестовый мастер","Дата и время (Москва): 2099-12-03 18:00"],
                            "confirm_label":"Записать клиента","state":"pending","paid":False}]},
                            {"id":"edit-ack","seq":4,"role":"assistant","intent":"edit_card",
                            "blocks":[{"type":"text","text":"Параметры обновлены."}]}]})
                        return
                    route.fulfill(json={"messages": [{"id": "test-card", "seq": 2, "role": "assistant", "text": "Проверьте параметры", "blocks": [
                        {"type": "confirm", "confirmation_id": "a" * 32, "revision": 0, "title": "Создать запись клиента?",
                         "details": ["Клиент: Тестовый клиент", "Услуга: Массаж", "Мастер: Тестовый мастер",
                                     "Дата и время (Москва): 2099-12-01 18:00"],
                         "confirm_label": "Записать клиента", "state": "pending", "paid": False}
                    ]}]})
                elif path == "admin/schedule/dispatch/contact":
                    dispatches.append(("private_contact", request.post_data_json))
                    if direct_mode and direct_duplicate_contact:
                        route.fulfill(status=409,json={"detail":"В CRM есть возможное совпадение"})
                    else:
                        route.fulfill(json={"business_id":1,"contact_key":"m:3","phone_hint":"•••• " + ("4567" if direct_mode else "0001")})
                elif path == "admin/schedule/dispatch/confirm":
                    body = request.post_data_json
                    dispatches.append(("confirm", body))
                    if structured_mode or direct_mode:
                        if lose_confirmation:
                            route.fulfill(status=502,json={"detail":"Ответ о выполнении потерян"})
                        else:
                            route.fulfill(json={"messages":[],"booking_receipt":receipt})
                        return
                    route.fulfill(json={"messages": [{"id": "test-result", "seq": 3, "role": "assistant", "text": "Запись подтверждена", "blocks": [
                        {"type": "text", "text": "BookingBot подтвердил создание записи №123."}
                    ]}]})
                elif path == "admin/schedule/dispatch/receipt":
                    dispatches.append(("receipt",request.post_data_json))
                    if not_accepted:
                        state = "declined" if request.post_data_json.get("abandon") is True else "not_accepted"
                        route.fulfill(json={"booking_receipt":None,"ok":False,"recovery_state":state,"text":"Проверка квитанции"})
                    else:
                        route.fulfill(json={"booking_receipt":receipt if receipt_available else None,
                                            "ok":receipt_available,"text":"Проверка квитанции"})
                else:
                    route.fallback()

            page.route("**/api/**", api)
            page.goto(url + "/admin/schedule", wait_until="domcontentloaded")
            plus = page.get_by_role("button", name="Записать клиента", exact=True)
            page.get_by_text("Удерживайте «+» — голос", exact=True).wait_for(timeout=15000)
            assert page.locator(".sched-dock").evaluate("(el) => {const children=[...el.children].map(c=>c.getBoundingClientRect());return Math.max(...children.map(c=>c.top))-Math.min(...children.map(c=>c.top)) < 12 && el.scrollWidth <= el.clientWidth + 1}")
            lang = page.locator('.sched-voice-language')
            assert lang.inner_text() == 'RU'
            lang.click()
            assert lang.inner_text() == 'EN'
            lang.click()
            assert lang.inner_text() == 'RU'
            assert not page.evaluate("async () => (await caches.keys()).includes('servgo-tinyasr-v1')")
            plus.click()
            page.get_by_role("dialog", name="Новая запись").wait_for()
            page.get_by_role("dialog", name="Новая запись").get_by_role("button", name="Закрыть", exact=True).click()
            assert not decodes

            def hold():
                box = plus.bounding_box()
                assert box, "Missing plus button"
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                page.mouse.move(x, y)
                page.mouse.down()
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
                page.wait_for_timeout(600)
                return x, y

            x, y = hold()
            page.mouse.move(x - 45, y, steps=4)
            assert abs(float(page.locator('.sched-glow .vg__knob').evaluate('(el) => parseFloat(el.style.left)')) - (x - 45)) < 3
            assert page.locator('.sched-glow canvas').evaluate('(el) => el.width >= 240')
            assert page.locator('.sched-glow .vg__glow').evaluate('(el) => getComputedStyle(el).backgroundImage.startsWith("radial-gradient")')
            page.mouse.move(x - 100, y, steps=4)
            assert page.get_by_text('Отпустите для отмены', exact=True).is_visible()
            page.mouse.up()
            page.locator(".sched-voice-overlay").wait_for(state="hidden")
            assert not decodes and not audio_posts, "Cancelled capture escaped"

            hold()
            page.mouse.up()
            command = page.get_by_label("Распознанная команда")
            command.get_by_text(voice_text, exact=True).wait_for(timeout=10000)
            command.get_by_role("button", name="Исправить текст", exact=True).click()
            transcript = page.locator("#schedule-voice-text")
            transcript.wait_for(timeout=10000)
            assert transcript.input_value() == voice_text
            assert len(decodes) == 1
            assert decodes == ["ru"] and not audio_posts
            assert not errors, errors
            card = page.get_by_label("Карточка записи")
            card.wait_for(timeout=10000)
            assert card.get_by_text("Тестовый клиент", exact=True).is_visible()
            assert [kind for kind, _ in dispatches] == ["message"]
            assert dispatches[0][1]["text"] == "Запиши на массаж завтра"
            transcript.fill("Запиши на массаж послезавтра")
            assert transcript.input_value() == "Запиши на массаж послезавтра"
            page.get_by_role("button", name="Отправить исправленный текст", exact=True).click()
            page.wait_for_function("() => !document.querySelector('.sched-dispatch-progress')")
            assert [kind for kind, _ in dispatches] == ["message", "message"]
            assert dispatches[1][1]["text"] == "Запиши на массаж послезавтра"
            assert card.get_by_text("2099-12-03 18:00", exact=True).is_visible()
            card.get_by_role("button", name="Записать", exact=True).click()
            page.get_by_text("BookingBot подтвердил создание записи №123.", exact=True).wait_for(timeout=10000)
            assert [kind for kind, _ in dispatches] == ["message", "message", "confirm"]
            assert dispatches[2][1]["confirmation_id"] == "a" * 32
            assert dispatches[2][1]["revision"] == 1 and dispatches[2][1]["accept"] is True
            assert dispatches[0][1]["session_id"] == dispatches[2][1]["session_id"]
            page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            assert len(decodes) == 1
            if width < 500:
                # Actual touch pointer events from Chromium CDP, not merely a
                # narrow viewport with a mouse. Cancel after crossing threshold.
                cdp = context.new_cdp_session(page)
                box = plus.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                def touch(kind, points):
                    cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
                touch("touchStart", [{"x": x, "y": y, "id": 1}])
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
                page.wait_for_timeout(500)
                touch("touchMove", [{"x": x - 100, "y": y, "id": 1}])
                assert page.get_by_text("Отпустите для отмены", exact=True).is_visible()
                touch("touchEnd", [])
                page.locator(".sched-voice-overlay").wait_for(state="hidden")
                assert len(decodes) == 1, "Touch cancel sent audio"
                # A second contact invalidates the first hold.
                touch("touchStart", [{"x": x, "y": y, "id": 1}])
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
                touch("touchStart", [{"x": x, "y": y, "id": 1}, {"x": x - 90, "y": y - 100, "id": 2}])
                touch("touchCancel", [])
                page.locator(".sched-voice-overlay").wait_for(state="hidden")
                assert len(decodes) == 1, "Interrupted multi-touch sent audio"
                print("PWA_ADMIN_VOICE_TOUCH_CANCEL_OK", flush=True)
            # The dispatcher remains the sole interpreter; a failed response
            # must not silently open or submit a separate local booking.
            voice_text = "Запиши Марину к Алексею на завтра на 12 часов. Номер: 8 900 000 00 01."
            dispatch_failure = True
            hold()
            page.mouse.up()
            page.get_by_role("button", name="Повторить команду", exact=True).wait_for(timeout=10000)
            assert not page.get_by_role("dialog", name="Новая запись").is_visible()
            assert [kind for kind, _ in dispatches].count("confirm") == 1
            assert "…0001" in dispatches[-1][1]["text"]
            page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            dispatch_failure = False
            # Ambiguity is resolved on the existing SDK card, with no mutation.
            voice_text = "Запиши Марину к Александру на массаж завтра в три."
            hold()
            page.mouse.up()
            ambiguous = page.get_by_label("Черновик записи")
            ambiguous.get_by_text("Уточните мастера или выберите его в карточке.", exact=True).wait_for()
            assert ambiguous.get_by_text("Во сколько?", exact=False).is_visible()
            assert ambiguous.locator("#draft-resource").input_value() == ""
            assert ambiguous.locator("#draft-time").input_value() == ""
            assert ambiguous.locator("#draft-service").input_value() == "11"
            assert ambiguous.locator("#draft-day").input_value() == "2099-12-01"
            session = dispatches[-1][1]["session_id"]
            voice_text = "К Петрову в 15."
            ambiguous.get_by_role("button", name="Уточнить голосом", exact=True).click()
            page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
            page.wait_for_timeout(600)
            page.get_by_role("button", name="Завершить", exact=True).click()
            page.wait_for_function("document.querySelector('#draft-resource')?.value === '23'")
            assert ambiguous.locator("#draft-time").input_value() == "15:00"
            assert ambiguous.locator("#draft-service").input_value() == "11"
            assert ambiguous.locator("#draft-day").input_value() == "2099-12-01"
            assert ambiguous.locator("#draft-name").input_value() == "Марина"
            assert dispatches[-1][1]["session_id"] == session
            assert [kind for kind, _ in dispatches].count("confirm") == 1
            page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            print("PWA_VOICE_AMBIGUOUS_NAME_AND_TIME_OK", flush=True)
            # Partial booking without customer: the user can see the exact
            # transcript and complete the same draft by typing or speaking.
            missing_client_mode = True
            voice_text = "Запиши на завтрак Илье, на замену масла, на 9:15."
            hold()
            page.mouse.up()
            partial = page.get_by_label("Черновик записи")
            partial.get_by_text("Кого записать?", exact=True).wait_for(timeout=10000)
            assert page.get_by_label("Распознанная команда").get_by_text(voice_text, exact=True).is_visible()
            assert partial.locator("#draft-service").input_value() == "11"
            assert partial.locator("#draft-resource").input_value() == "22"
            assert partial.locator("#draft-day").input_value() == "2099-12-01"
            assert partial.locator("#draft-time").input_value() == "09:15"
            assert not partial.get_by_label("Имя нового клиента").is_visible()
            partial.get_by_label("Поиск клиента по имени").fill("Александр")
            partial.get_by_role("button",name="Найти клиента",exact=True).click()
            partial.locator("#draft-contact").wait_for()
            params = dispatches[-1][1]["chip"]["params"]
            assert params["client_name"] == "Александр" and params["time"] == "09:15" and params["service_id"] == "11" and params["resource_id"] == "22"
            assert "contact_key" not in params
            assert partial.get_by_role("button", name="Назвать голосом",exact=True).is_visible()
            voice_text = "Александр"
            partial.get_by_role("button",name="Назвать голосом",exact=True).click()
            page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
            page.wait_for_timeout(600)
            page.get_by_role("button", name="Завершить", exact=True).click()
            page.wait_for_function("() => !document.querySelector('.sched-dispatch-progress') && document.querySelector('.sched-command-text')?.textContent === 'Александр'")
            partial.locator("#draft-contact").wait_for()
            assert partial.locator("#draft-time").input_value() == "09:15"
            assert [kind for kind, _ in dispatches].count("confirm") == 1
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            missing_client_mode = False
            # These are actual TinyASR transcripts of synthetic phone dictations.
            # A damaged phone label must not expose unmasked digits to dispatch.
            for voice_text in ("For nick 9003+0000 alone.", "Phone bare rate 90000000 alone.",
                               "Book a hear quote for Annaturday. Phone number rate 900301234."):
                sent = len(dispatches)
                hold()
                page.mouse.up()
                page.get_by_text("Команда осталась на устройстве.", exact=False).wait_for(timeout=10000)
                assert len(dispatches) == sent
                page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            print("PWA_VOICE_DAMAGED_PHONE_STAYS_LOCAL_OK", flush=True)
            # An ambiguous numeric transcript must not be repaired by guessing.
            voice_text = "Запиши Марину к Алексею на завтра на 12 часов. Номер: 8 900 30 00 01 14:30."
            draft_mode = True
            draft_matches = True
            hold()
            page.mouse.up()
            incomplete = page.get_by_label("Черновик записи")
            incomplete.wait_for(timeout=10000)
            incomplete.get_by_text("Не хватает цифр: 1. Уточните номер.", exact=True).wait_for()
            assert incomplete.get_by_label("Телефон нового клиента").input_value().replace(" ", "").replace("-", "") == "900300001"
            assert incomplete.get_by_role("button", name="Добавить клиента", exact=True).is_disabled()
            assert incomplete.locator("#draft-contact").input_value() == ""
            draft_matches = False
            assert incomplete.get_by_role("button", name="Уточнить голосом", exact=True).is_visible()
            assert "8 900 30 00 01" not in dispatches[-1][1]["text"]
            assert "…0001 14:30" in dispatches[-1][1]["text"]
            previous_session = dispatches[-1][1]["session_id"]
            # Phone-only follow-up on the SAME draft, without repeating "номер".
            def clarify_phone(value, expected):
                nonlocal voice_text
                voice_text = value
                incomplete.get_by_role("button", name="Уточнить голосом", exact=True).click()
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
                page.wait_for_timeout(600)
                page.get_by_role("button", name="Завершить", exact=True).click()
                page.wait_for_function("(expected) => document.querySelector('#draft-phone')?.value === expected && !document.querySelector('.sched-dispatch-progress')", arg=expected, timeout=10000)
                assert dispatches[-1][1]["session_id"] == previous_session
                params = dispatches[-1][1]["chip"]["params"]
                assert params["phone_hint"] == "0001" and params["client_name"] == "Марина"
                assert params["time"] == "12:00" and params["resource_id"] == "22"
                assert "text" not in dispatches[-1][1] or not dispatches[-1][1]["text"]
                assert "phone" not in params
            clarify_phone("8 900 три нуля 00 01", "900 000-00-01")
            clarify_phone("Телефон: 8 903 три ноля 00 01", "903 000-00-01")
            clarify_phone("Phone number: plus 7 904 triple zero 00 01", "904 000-00-01")
            clarify_phone("Phone: 8 900 three zeros 00 01", "900 000-00-01")
            # A different full number with the same suffix replaces the active
            # draft candidate; no historical suffix lookup may revive the old one.
            clarify_phone("8 901 111 00 01", "901 111-00-01")
            clarify_phone("8 900 30 00 01", "900 300-00-1")
            incomplete.get_by_text("Не хватает цифр: 1. Уточните номер.", exact=True).wait_for()
            clarify_phone("8 900 три нуля 00 01", "900 000-00-01")
            draft = page.get_by_label("Черновик записи")
            draft.wait_for(timeout=10000)
            draft.locator('[data-booking-sdk-picker="draft-service"] select').wait_for()
            assert draft.locator('[data-booking-sdk-picker="draft-resource"] select').count() == 1
            assert draft.locator("#draft-resource").input_value() == "22"
            assert draft.locator("#draft-time").input_value() == "12:00"
            assert draft.locator("#draft-day").input_value() == "2099-12-01"
            assert draft.locator("#draft-service").input_value() == ""
            assert draft.get_by_text("Какую услугу выбрать?", exact=True).is_visible()
            assert draft.get_by_label("Имя нового клиента").input_value() == "Марина"
            assert draft.get_by_label("Код страны").input_value() == "+7"
            assert draft.get_by_label("Телефон нового клиента").input_value() == "900 000-00-01"
            assert dispatches[-1][0] == "message" and dispatches[-1][1]["chip"]["params"]["phone_hint"] == "0001"
            # Local contact edits survive an unrelated successful voice turn.
            draft.get_by_label("Имя нового клиента").fill("Марина Иванова")
            draft.get_by_label("Телефон нового клиента").fill("9022220001")
            voice_text = "К Алексею"
            draft.get_by_role("button", name="Уточнить голосом", exact=True).click()
            page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
            page.wait_for_timeout(600)
            with page.expect_response(lambda response: "/api/admin/schedule/dispatch/messages" in response.url):
                page.get_by_role("button", name="Завершить", exact=True).click()
            page.wait_for_function("() => !document.querySelector('.sched-dispatch-progress') && document.querySelector('.sched-command-text')?.textContent === 'К Алексею'")
            assert draft.get_by_label("Имя нового клиента").input_value() == "Марина Иванова"
            assert draft.get_by_label("Телефон нового клиента").input_value() == "902 222-00-01"
            assert draft.locator("#draft-time").input_value() == "12:00"
            draft.get_by_label("Имя нового клиента").fill("Марина")
            draft.get_by_label("Телефон нового клиента").fill("9000000001")
            service = draft.locator("#draft-service")
            service.focus()
            service.evaluate("(node) => { window.__sdkPickerBefore = node }")
            service.select_option("11")
            page.wait_for_function("() => document.querySelector('#draft-service')?.value === '11'")
            assert service.evaluate("(node) => node === window.__sdkPickerBefore && document.activeElement === node")
            assert draft.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1")
            draft.get_by_role("button", name="Добавить клиента", exact=True).click()
            page.wait_for_function("() => document.querySelector('#draft-contact')?.value === 'm:3'")
            assert draft.locator('[data-booking-sdk-picker="draft-contact"] select').count() == 1
            assert dispatches[-2] == ("private_contact", {"name":"Марина","phone":"+79000000001"})
            assert dispatches[-1][1]["chip"]["params"]["service_id"] == "11"
            assert "phone" not in dispatches[-1][1]["chip"]["params"]
            draft.get_by_text("Выбранное время занято или недоступно.", exact=True).wait_for()
            draft.get_by_role("button", name="12:30", exact=True).click()
            draft.get_by_text("Время свободно по текущему расписанию", exact=True).wait_for()
            assert draft.locator("#draft-time").input_value() == "12:30"
            assert dispatches[-1][1]["chip"]["params"]["contact_key"] == "m:3"
            assert dispatches[-1][1]["chip"]["params"]["time"] == "12:30"
            # A failed follow-up recognition must not destroy the live draft.
            previous_session = dispatches[-1][1]["session_id"]
            voice_text = ''
            draft.get_by_role('button', name='Уточнить голосом', exact=True).click()
            page.get_by_text('Слушаю…', exact=True).wait_for(timeout=10000)
            page.wait_for_timeout(600)
            page.get_by_role('button', name='Завершить', exact=True).click()
            page.get_by_text('Не удалось разобрать речь. Попробуйте ещё раз.', exact=True).wait_for(timeout=10000)
            assert draft.locator('#draft-time').input_value() == '12:30'
            assert draft.locator('#draft-contact').input_value() == 'm:3'
            assert dispatches[-1][1]['session_id'] == previous_session
            assert [kind for kind, _ in dispatches].count("confirm") == 1
            # The long-lived visibility listener must read the latest epoch,
            # not the initial zero from when the schedule was mounted.
            before_interrupt = len(decodes)
            draft.get_by_role('button', name='Уточнить голосом', exact=True).click()
            page.get_by_text('Слушаю…', exact=True).wait_for(timeout=10000)
            page.evaluate("""() => {
              Object.defineProperty(document, 'visibilityState', {configurable:true, value:'hidden'});
              document.dispatchEvent(new Event('visibilitychange'));
              delete document.visibilityState;
            }""")
            page.get_by_text('Запись прервана: приложение потеряло активность.', exact=True).wait_for(timeout=10000)
            assert draft.locator('#draft-time').input_value() == '12:30'
            assert draft.locator('#draft-contact').input_value() == 'm:3'
            assert dispatches[-1][1]['session_id'] == previous_session
            assert len(decodes) == before_interrupt
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            structured_mode = True
            draft_mode = False
            voice_text = "Запиши Марину на массаж"
            hold()
            page.mouse.up()
            sdk = page.locator("[data-booking-sdk-confirmation] .sg-booking-card")
            sdk.wait_for(timeout=10000)
            assert sdk.get_by_text("Марина",exact=True).is_visible()
            assert sdk.get_by_text("01.12.2099, 12:30 (МСК)",exact=True).is_visible()
            sdk.locator(".sg-booking-primary").evaluate("(node) => node.click()")
            assert [kind for kind, _ in dispatches].count("confirm") == 1
            sdk.locator(".sg-booking-primary").click()
            sdk.locator('[data-state="done"]').wait_for()
            assert dispatches[-1][1]["booking_display"] == preview
            assert dispatches[-1][1]["revision"] == 0
            assert page.evaluate("localStorage.getItem('servgo.booking.pending.v1:1:1')") is None
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            # A lost response must survive an actual page reload without a second write.
            lose_confirmation = True
            preview = {**preview,"operation_ref":"another_sealed_ref"}
            hold()
            page.mouse.up()
            sdk.wait_for(timeout=10000)
            sdk.locator(".sg-booking-primary").click()
            sdk.locator('[data-state="unknown"]').wait_for()
            assert not sdk.locator(".sg-booking-primary").is_visible()
            pending = page.evaluate("JSON.parse(localStorage.getItem('servgo.booking.pending.v1:1:1'))")
            assert pending["confirmationId"] == "c"*32 and "preview" not in pending
            assert dispatches[-1][1]["session_id"] == pending["surface"]["session_id"]
            page.reload(wait_until="domcontentloaded")
            recover = page.get_by_role("button",name="Проверить незавершённую запись",exact=True)
            recover.wait_for(timeout=15000)
            assert not plus.is_enabled()
            assert page.locator(".sched-recovery-slot").get_by_role("button",name="Проверить незавершённую запись",exact=True).count() == 1
            assert recover.evaluate("(el) => {const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}")
            recover.click()
            page.get_by_text("Квитанция пока не подтверждена.",exact=False).wait_for()
            assert [kind for kind, _ in dispatches].count("confirm") == 3
            receipt_available = True
            recover.click()
            page.get_by_text("Операция подтверждена. Расписание обновлено.",exact=True).wait_for()
            assert dispatches[-1][0] == "receipt"
            assert dispatches[-1][1]["session_id"] == pending["surface"]["session_id"]
            assert page.evaluate("localStorage.getItem('servgo.booking.pending.v1:1:1')") is None
            assert plus.is_enabled()
            # When the original approval never reached Growth, recovery must
            # offer explicit dismissal rather than leave the schedule locked.
            receipt_available = False
            not_accepted = True
            preview = {**preview,"operation_ref":"unaccepted_ref"}
            hold()
            page.mouse.up()
            sdk.wait_for(timeout=10000)
            sdk.locator(".sg-booking-primary").click()
            sdk.locator('[data-state="unknown"]').wait_for()
            page.reload(wait_until="domcontentloaded")
            recover.wait_for(timeout=15000)
            recover.click()
            abandon = page.get_by_role("button",name="Отменить неподтверждённую операцию",exact=True)
            abandon.wait_for(timeout=10000)
            assert not plus.is_enabled()
            assert dispatches[-1][0] == "receipt" and "abandon" not in dispatches[-1][1]
            abandon.click()
            page.get_by_text("Неподтверждённая операция отменена. Можно создать новую запись.",exact=True).wait_for()
            assert dispatches[-1][0] == "receipt" and dispatches[-1][1]["abandon"] is True
            assert [kind for kind, _ in dispatches].count("confirm") == 4
            assert plus.is_enabled()
            assert page.evaluate("localStorage.getItem('servgo.booking.pending.v1:1:1')") is None
            # Single deliberate click completes the existing voice draft.
            structured_mode = False
            direct_mode = True
            lose_confirmation = False
            not_accepted = False
            voice_text = "Запиши на завтра к Илье на замену масла на 9:15"
            before_direct = len(dispatches)
            hold()
            page.mouse.up()
            direct = page.get_by_label("Черновик записи")
            direct.get_by_role("button",name="Новый клиент",exact=True).click()
            assert not page.get_by_role("button",name="Записать вручную",exact=True).is_visible()
            direct.get_by_label("Имя нового клиента").fill("Александр")
            country = direct.get_by_label("Код страны")
            phone = direct.get_by_label("Телефон нового клиента")
            assert country.input_value() == "+7"
            assert phone.get_attribute("placeholder") == "900 123-45-67"
            country.select_option("+375")
            assert phone.get_attribute("placeholder") == "29 123-45-67"
            assert page.evaluate("localStorage.getItem('servgo.booking.phone-country.v1')") == "+375"
            phone.fill("+49123456789")
            direct.get_by_text("Введите номер с кодом +7 или +375.",exact=True).wait_for()
            assert not direct.get_by_role("button",name="Записать",exact=True).is_enabled()
            phone.fill("29123456")
            assert not direct.get_by_role("button",name="Записать",exact=True).is_enabled()
            phone.fill("291234567")
            assert phone.input_value() == "29 123-45-67"
            assert direct.get_by_role("button",name="Записать",exact=True).is_enabled()
            direct.get_by_role("button",name="Записать",exact=True).evaluate("(node) => node.click()")
            assert len(dispatches) == before_direct + 1
            direct.get_by_role("button",name="Записать",exact=True).click()
            page.get_by_text("Запись №123 создана",exact=True).wait_for(timeout=15000)
            calls = dispatches[before_direct:]
            assert [kind for kind,_ in calls] == ["message","private_contact","message","message","confirm"], calls
            assert calls[1][1] == {"name":"Александр","phone":"+375291234567"}
            assert calls[2][1]["chip"]["params"]["time"] == "09:15"
            assert calls[3][1]["chip"]["params"] == {"contact_key":"m:3","service_id":"11","resource_id":"22","day":"2099-12-01","time":"09:15"}
            assert calls[4][1]["booking_display"]["contact_key"] == "m:3"
            assert calls[4][1]["booking_display"]["price"] == 1000
            assert page.evaluate("localStorage.getItem('servgo.booking.pending.v1:1:1')") is None
            assert page.evaluate("!Object.values(localStorage).some(v=>typeof v==='string' && v.includes('291234567'))")
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            page.reload(wait_until="domcontentloaded")
            page.get_by_text("Удерживайте «+» — голос",exact=True).wait_for(timeout=15000)
            # If price changed, one click must not silently approve it.
            direct_price_changed = True
            before_direct = len(dispatches)
            hold()
            page.mouse.up()
            direct.get_by_role("button",name="Новый клиент",exact=True).click()
            assert country.input_value() == "+375"
            direct.get_by_label("Имя нового клиента").fill("Александр")
            phone.fill("+375 (29) 123-45-67")
            assert phone.input_value() == "29 123-45-67"
            direct.get_by_role("button",name="Записать",exact=True).click()
            sdk.locator('[data-state="ready"]').wait_for(timeout=15000)
            assert not any(kind=="confirm" for kind,_ in dispatches[before_direct:])
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            # Wrong target is rejected even when the signed preview is well-formed.
            direct_price_changed = False
            direct_wrong_slot = True
            before_direct = len(dispatches)
            hold()
            page.mouse.up()
            direct.get_by_role("button",name="Новый клиент",exact=True).click()
            direct.get_by_label("Имя нового клиента").fill("Александр")
            phone.fill("291234567")
            direct.get_by_role("button",name="Записать",exact=True).click()
            page.get_by_text("Параметры записи не совпали с выбранными. Проверьте черновик.",exact=True).wait_for(timeout=15000)
            assert direct.locator("#draft-time").input_value() == "09:15"
            assert not sdk.is_visible()
            assert not any(kind=="confirm" for kind,_ in dispatches[before_direct:])
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            # Duplicate CRM contact should retain the draft and prompt selection.
            direct_wrong_slot = False
            direct_duplicate_contact = True
            before_direct = len(dispatches)
            hold()
            page.mouse.up()
            direct.get_by_role("button",name="Новый клиент",exact=True).click()
            direct.get_by_label("Имя нового клиента").fill("Александр")
            phone.fill("291234567")
            direct.get_by_role("button",name="Записать",exact=True).click()
            page.get_by_text("Такой телефон уже есть в CRM. Найдите и выберите существующего клиента.",exact=True).wait_for(timeout=15000)
            assert direct.locator("#draft-time").input_value() == "09:15"
            assert phone.input_value() == "29 123-45-67"
            assert [kind for kind,_ in dispatches[before_direct:]] == ["message","private_contact"]
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            # Ambiguous outcome keeps receipt recovery and never retries confirm.
            direct_duplicate_contact = False
            lose_confirmation = True
            before_direct = len(dispatches)
            hold()
            page.mouse.up()
            direct.get_by_role("button",name="Новый клиент",exact=True).click()
            direct.get_by_label("Имя нового клиента").fill("Александр")
            phone.fill("291234567")
            direct.get_by_role("button",name="Записать",exact=True).click()
            sdk.locator('[data-state="unknown"]').wait_for(timeout=15000)
            assert not sdk.locator(".sg-booking-primary").is_visible()
            assert page.evaluate("!!localStorage.getItem('servgo.booking.pending.v1:1:1')")
            receipt_available = True
            sdk.get_by_role("button",name="Проверить результат",exact=True).click()
            page.get_by_text("Запись №123 создана",exact=True).wait_for(timeout=15000)
            assert [kind for kind,_ in dispatches[before_direct:]].count("confirm") == 1
            assert page.evaluate("localStorage.getItem('servgo.booking.pending.v1:1:1')") is None
            page.get_by_role("dialog",name="Голосовой ввод").get_by_role("button",name="Закрыть",exact=True).click()
            direct_mode = False
            lose_confirmation = False
            print("PWA_ADMIN_VOICE_PHONE_DIRECT_BOOKING_OK",flush=True)
            # User-reported Android long press and duplicated service choices.
            catalogue_mode = True
            voice_text = "Покажи список услуг"
            page.get_by_text("Удерживайте «+» — голос", exact=True).wait_for(timeout=15000)
            before = len(decodes)
            if width < 500:
                plus.tap()
                page.get_by_role("dialog", name="Новая запись").wait_for()
                page.get_by_role("dialog", name="Новая запись").get_by_role("button", name="Закрыть", exact=True).click()
                box = plus.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                touch("touchStart", [{"x": x, "y": y, "id": 1}])
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
                page.wait_for_timeout(1200)
                hint = page.locator(".sched-cancel-default")
                assert hint.evaluate("(el) => getComputedStyle(el).userSelect === 'none'")
                assert hint.evaluate("(el) => !el.dispatchEvent(new Event('selectstart',{bubbles:true,cancelable:true}))")
                assert hint.evaluate("(el) => !el.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true}))")
                assert page.get_by_text("Слушаю…", exact=True).is_visible()
                touch("touchEnd", [])
            else:
                hold()
                page.mouse.up()
            choices = page.get_by_role("group", name="Выбор услуги")
            choices.wait_for(timeout=10000)
            assert len(decodes) == before + 1
            assert choices.get_by_role("button").count() == 2
            assert page.get_by_role("button", name="Выбрать: Массаж", exact=True).count() == 0
            assert page.get_by_role("button", name="Завтра", exact=True).is_visible()
            choices.get_by_role("button", name="Стрижка", exact=False).click()
            page.wait_for_function("() => !document.querySelector('.sched-dispatch-progress')")
            assert dispatches[-1][1]["chip"]["params"] == {"service_id":"12","day":"2099-12-01"}
            if width < 500:
                handle = page.get_by_role("button", name="Развернуть карточку", exact=True)
                panel = page.get_by_role("dialog", name="Голосовой ввод")
                box = handle.bounding_box()
                hx, hy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                touch("touchStart", [{"x": hx, "y": hy, "id": 1}])
                touch("touchMove", [{"x": hx, "y": hy - 80, "id": 1}])
                assert abs(panel.evaluate("(el) => new DOMMatrixReadOnly(getComputedStyle(el).transform).m42") + 80) < 3
                touch("touchEnd", [])
                page.get_by_role("button", name="Свернуть карточку", exact=True).wait_for()
                page.wait_for_timeout(350)
                assert panel.evaluate("(el) => el.getBoundingClientRect().height >= innerHeight * .85")
                assert choices.get_by_role("button").count() == 2
                page.get_by_role("button", name="Свернуть карточку", exact=True).click()
                handle.wait_for()
                box = handle.bounding_box()
                hx, hy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                touch("touchStart", [{"x": hx, "y": hy, "id": 1}])
                touch("touchMove", [{"x": hx, "y": hy + 40, "id": 1}])
                assert abs(panel.evaluate("(el) => new DOMMatrixReadOnly(getComputedStyle(el).transform).m42") - 40) < 3
                assert panel.locator("..").evaluate("(el) => Number(getComputedStyle(el).backgroundColor.split(',').pop().replace(')','')) < .74")
                touch("touchCancel", [])
                page.wait_for_timeout(250)
                assert handle.is_visible()
                box = handle.bounding_box()
                hx, hy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                touch("touchStart", [{"x": hx, "y": hy, "id": 1}])
                touch("touchMove", [{"x": hx, "y": hy + panel.bounding_box()["height"] * .6, "id": 1}])
                touch("touchEnd", [])
                page.locator(".sched-voice-overlay").wait_for(state="hidden")
                print("PWA_ADMIN_VOICE_SHEET_DRAG_OK", flush=True)
            else:
                page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            # Hold past a short advertised duration: the timer ends capture,
            # releasing the still-held pointer must not abort the result or
            # open the manual booking form.
            capability_max_ms = 1200
            page.reload(wait_until="domcontentloaded")
            page.get_by_text("Удерживайте «+» — голос", exact=True).wait_for(timeout=15000)
            page.locator('.sched-voice-language').click()
            before_timeout = len(decodes)
            if width < 500:
                box = plus.bounding_box()
                x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                touch("touchStart", [{"x":x,"y":y,"id":1}])
                page.get_by_text("Слушаю…", exact=True).wait_for(timeout=10000)
            else:
                hold()
            page.get_by_role("group", name="Выбор услуги").wait_for(timeout=15000)
            if width < 500:
                touch("touchEnd", [])
            else:
                page.mouse.up()
            assert len(decodes) == before_timeout + 1 and decodes[-1] == 'en'
            assert not audio_posts
            assert page.get_by_role("group", name="Выбор услуги").is_visible()
            assert not page.get_by_role("dialog", name="Новая запись").is_visible()
            # Simulate the OS returning a real fake-device stream only after
            # the user has let go. It must be released, not recorded/uploaded.
            page.get_by_role("dialog", name="Голосовой ввод").get_by_role("button", name="Закрыть", exact=True).click()
            page.evaluate("""() => {
              const media = navigator.mediaDevices;
              const original = media.getUserMedia.bind(media);
              media.getUserMedia = (...args) => new Promise(resolve => {
                window.__resolveLateVoice = async () => {
                  const stream = await original(...args);
                  window.__lateVoiceStream = stream;
                  media.getUserMedia = original;
                  resolve(stream);
                };
              });
            }""")
            before_permission = len(decodes)
            box = plus.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            if width < 500:
                touch("touchStart", [{"x":x,"y":y,"id":1}])
            else:
                page.mouse.move(x, y)
                page.mouse.down()
            page.locator(".sched-voice-heading [role=status]").filter(has_text="Подключаю микрофон…").wait_for(timeout=10000)
            page.wait_for_function("() => typeof window.__resolveLateVoice === 'function'")
            if width < 500:
                touch("touchEnd", [])
            else:
                page.mouse.up()
            page.get_by_text("Микрофон ещё не был готов. Разрешите доступ и повторите запись.", exact=True).wait_for()
            page.evaluate("() => window.__resolveLateVoice()")
            page.wait_for_function("() => window.__lateVoiceStream?.getTracks().every(t => t.readyState === 'ended')")
            assert len(decodes) == before_permission
            assert not page.get_by_role("dialog", name="Новая запись").is_visible()
            assert not audio_posts
            print("PWA_ADMIN_VOICE_CAPTURE_LIFECYCLE_OK", flush=True)
            assert not errors, errors
            context.close()
            print(f"PWA_ADMIN_VOICE_GESTURE_OK {width}x{height}", flush=True)
    finally:
        browser.close()


def check_lazy_navigation(browser, url):
    """Hold lazy route JS rather than guessing network delay from a timer."""
    for width in (390, 1280):
        ctx = browser.new_context(viewport={"width": width, "height": 844},
                                  service_workers="block")
        try:
            ctx.add_init_script("""
              localStorage.setItem('token','owner-fixture-token');
              localStorage.setItem('userRole','owner');
              localStorage.setItem('servgoUserId','1');
            """)
            page = ctx.new_page()
            held = []
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/assets/SchedulePage-*.js", lambda route: held.append(route))
            page.goto(url + "/admin", wait_until="domcontentloaded")
            page.get_by_role("heading", name="Панель управления", exact=True).wait_for(timeout=15000)
            page.locator('.ds-bottomnav a[href="/admin/schedule"]').click()
            page.get_by_text("Загружаем раздел…", exact=True).wait_for(timeout=10000)
            page.get_by_role("heading", name="Расписание", exact=True).wait_for()
            assert held, "The schedule chunk must actually be delayed"
            assert page.locator(".ds-bottomnav").is_visible()
            assert page.locator(".ds-screen:visible").count() == 1
            assert page.locator(".bf-root:visible").count() == 0, "Admin route flashed a client frame"
            # The placeholder navigation remains interactive. Leaving while
            # loading must not mount the abandoned schedule afterward.
            page.locator('.ds-bottomnav a[href="/admin"]').click()
            page.get_by_role("heading", name="Панель управления", exact=True).wait_for()
            for route in held:
                route.continue_()
            page.wait_for_function("location.pathname === '/admin'")
            assert page.locator(".sched-screen:visible").count() == 0
            page.locator('.ds-bottomnav a[href="/admin/schedule"]').click()
            page.locator(".sched-screen").wait_for(timeout=15000)
            assert page.locator(".ds-bottomnav").is_visible()
            assert page.locator(".ds-screen:visible").count() == 1
            assert not errors, errors
            print(f"PWA_BROWSER_LAZY_NAVIGATION_OK width={width}", flush=True)
        finally:
            ctx.close()


def check_denied_auth_cleanup(browser, url):
    """A rejected saved session must finish old cookie cleanup before new login."""
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              service_workers="block")
    try:
        ctx.add_init_script("""
          if (!localStorage.getItem('servgoExplicitLogout')) {
            localStorage.setItem('token','expired-owner-fixture-token');
            localStorage.setItem('userRole','owner');
            localStorage.setItem('servgoUserId','1');
          }
        """)
        page = ctx.new_page()
        held = []
        page.route("**/api/auth/me", lambda route: route.fulfill(
            status=401, content_type="application/json", body='{"detail":"Expired"}'))
        page.route("**/api/auth/logout", lambda route: held.append(route))
        page.route("**/studio/session/logout", lambda route: route.fulfill(status=200, body="ok"))
        page.goto(url + "/admin/schedule", wait_until="domcontentloaded")
        page.wait_for_function("localStorage.getItem('servgoExplicitLogout') === '1'")
        page.get_by_text("Восстанавливаем вход", exact=False).first.wait_for(timeout=7000)
        page.wait_for_timeout(300)
        assert held, "Old cookie logout must actually be pending"
        assert page.url.endswith("/admin/schedule"), "New login opened before old logout finished"
        assert page.locator(".ds-screen").count() == 0
        assert page.evaluate("localStorage.getItem('token')") is None
        for route in held:
            route.continue_()
        page.wait_for_url(lambda target: "/login" in target, timeout=15000)
        assert page.evaluate("localStorage.getItem('servgoExplicitLogout')") == "1"
        print("PWA_BROWSER_DENIED_AUTH_CLEANUP_OK", flush=True)
    finally:
        ctx.close()


def check_js_recovery(browser, url):
    """Fail the real entry and lazy bundles; inspect the visible recovery UI."""
    import re
    entry = re.search(r'<script[^>]+type="module"[^>]+src="([^"]+)"',
                      (DIST / "index.html").read_text(encoding="utf-8"))
    assert entry, "Built module entry was not found"
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              service_workers="block")
    try:
        ctx.add_init_script("""
          localStorage.setItem('token','owner-fixture-token');
          localStorage.setItem('userRole','owner');
          localStorage.setItem('servgoUserId','1');
        """)
        page = ctx.new_page()
        failures = []
        entry_url = url + entry.group(1)
        def abort_entry(route):
            failures.append(route.request.url)
            route.abort()
        page.route(entry_url, abort_entry)
        page.goto(url + "/admin", wait_until="commit")
        page.locator("#sg-boot-recovery-panel").wait_for(timeout=15000)
        assert len(failures) == 2, "Entry failure must trigger exactly one cold retry"
        page.wait_for_timeout(300)
        assert len(failures) == 2, "Unbounded automatic reload"
        page.unroute(entry_url, abort_entry)
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#sg-boot-refresh").click()
        page.get_by_role("heading", name="Панель управления", exact=True).wait_for(timeout=15000)
        assert page.locator("#sg-boot-recovery-panel").is_hidden()
        page.wait_for_function("sessionStorage.getItem('servgo:boot-retry:v1') === null")
        # A lazy module failure after mount must preserve navigation and not
        # reload the document, even though React cannot retry a cached import.
        page.evaluate("window.__recoverySentinel = 'same-document'")
        page.route("**/assets/SchedulePage-*.js", lambda route: route.abort())
        page.locator('.ds-bottomnav a[href="/admin/schedule"]').click()
        page.get_by_role("heading", name="Не удалось загрузить раздел", exact=True).wait_for(timeout=10000)
        assert page.locator(".ds-bottomnav").is_visible()
        assert page.evaluate("window.__recoverySentinel") == "same-document"
        page.locator('.ds-bottomnav a[href="/admin"]').click()
        page.get_by_role("heading", name="Панель управления", exact=True).wait_for(timeout=10000)
        assert page.evaluate("window.__recoverySentinel") == "same-document"
        print("PWA_BROWSER_JS_RECOVERY_OK", flush=True)
    finally:
        ctx.close()


def check_dashboard_recovery(browser, url):
    """A failed stats read is not zero revenue; retry in the same admin shell."""
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              service_workers="block")
    try:
        ctx.add_init_script("""
          localStorage.setItem('token','owner-fixture-token');
          localStorage.setItem('userRole','owner');
          localStorage.setItem('servgoUserId','1');
        """)
        page = ctx.new_page()
        errors = []
        calls = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def dashboard(route):
            calls.append(route.request.method)
            if len(calls) == 1:
                route.fulfill(status=503, json={"detail": "Temporary fixture failure"})
            else:
                route.fulfill(json={"today_bookings": 0, "total_revenue": 0,
                                    "confirmed_count": 0, "pending_count": 0})

        page.route("**/api/admin/dashboard", dashboard)
        page.goto(url + "/admin", wait_until="domcontentloaded")
        page.get_by_role("heading", name="Панель управления", exact=True).wait_for(timeout=15000)
        failed = page.get_by_role("alert").filter(has_text="Не удалось загрузить статистику.")
        failed.wait_for(timeout=15000)
        assert page.locator(".dash-stats .dash-stat").count() == 0
        assert page.locator(".ds-bottomnav").is_visible()
        assert calls == ["GET"], "A failed read must not start an unbounded retry loop"
        page.evaluate("window.__dashboardRecovery = 'same-document'")
        failed.get_by_role("button", name="Повторить", exact=True).click()
        stats = page.locator(".dash-stats .dash-stat")
        stats.first.wait_for(timeout=15000)
        assert stats.count() == 4
        assert "0" in stats.filter(has_text="Записей сегодня").inner_text()
        assert "0 ₽" in stats.filter(has_text="Стоимость записей").inner_text()
        assert failed.count() == 0
        assert page.evaluate("window.__dashboardRecovery") == "same-document"
        assert calls == ["GET", "GET"]
        assert not errors, errors
        print("PWA_BROWSER_DASHBOARD_RETRY_OK", flush=True)
    finally:
        ctx.close()


def main(voice_only=False):
    if not (DIST / "sw.js").is_file():
        raise RuntimeError("Build web/frontend/dist first")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as p:
            if voice_only:
                check_admin_voice(p, url)
                return
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("""
              localStorage.setItem('token','servgo-browser-offline-fixture');
              localStorage.setItem('userRole','client');
              localStorage.setItem('userName','Тестовый пользователь');
            """)
            seen_api = []
            page.on("response", lambda response: seen_api.append({
              "url": response.url.split("?", 1)[0],
              "status": response.status,
            }) if "/api/" in response.url else None)
            # A saved token is not proof of the current identity. Hold the
            # actual auth response while inspecting the first rendered frame.
            server.auth_me_gate = threading.Event()
            seen_requests = []
            page.on("request", lambda request: seen_requests.append(request.url))
            try:
                page.goto(url + "/my", wait_until="domcontentloaded")
                page.get_by_text("Восстанавливаем вход", exact=False).first.wait_for(timeout=7000)
                assert page.locator("body > .bf-root").count() == 1
                assert page.locator(".bf-tabbar").is_visible()
                assert page.get_by_role("link", name="Профиль", exact=True).count() == 0
                assert page.get_by_text(SERVICE, exact=False).count() == 0
                assert not any("/api/my/bookings" in request for request in seen_requests)
            finally:
                server.auth_me_gate.set()
                server.auth_me_gate = None
            try:
                page.get_by_text(SERVICE, exact=False).first.wait_for(timeout=12000)
            except Exception:
                print("PWA_BROWSER_DIAGNOSTICS", json.dumps({
                    "url": page.url, "body": page.locator("body").inner_text()[:1400],
                    "api": seen_api[-20:], "pageErrors": errors[-12:],
                    "token": page.evaluate("!!localStorage.getItem('token')"),
                }, ensure_ascii=False), flush=True)
                raise
            page.evaluate("""async () => {
              const ready = await navigator.serviceWorker.ready;
              if (!ready.active) throw Error('No active service worker');
              await new Promise((resolve,reject) => {
                const req=indexedDB.open('servgo-offline-snapshots-v1');
                req.onerror=()=>reject(req.error);
                req.onsuccess=()=>{
                  const db=req.result;
                  const tx=db.transaction('snapshots','readonly');
                  const all=tx.objectStore('snapshots').getAll();
                  all.onsuccess=()=>{
                    if (!all.result.some(v=>v.id.includes('/my/bookings'))) {
                      reject(Error('Booking snapshot not saved'))
                    } else resolve();
                  };
                  all.onerror=()=>reject(all.error);
                  tx.oncomplete=()=>db.close();
                };
              });
            }""")
            context.set_offline(True)
            # Browser navigation is now served by SW v4's generic app shell.
            page.goto(url + "/my", wait_until="domcontentloaded")
            page.get_by_text(SERVICE, exact=False).first.wait_for(timeout=15000)
            page.get_by_text("Нет соединения", exact=False).first.wait_for(timeout=10000)
            has_cancel=page.get_by_role("button", name="Отменить").count()
            if has_cancel:
                assert page.get_by_role("button", name="Отменить").first.is_disabled(), \
                    "Offline booking mutation must be disabled"
            assert not errors, errors
            print("PWA_BROWSER_COLD_OFFLINE_OK", json.dumps({
                "route":"/my","offline":True,"booking_visible":True,
                "service_worker":"v4","mutations_disabled":True,
            }, ensure_ascii=False), flush=True)
            # Reconnect in the already-mounted application, with a changed
            # server result. A cached booking alone must not count as recovery.
            page.evaluate("window.__reconnectSentinel = 'same-document'")
            recovered_service = "Обновлённая запись после восстановления связи"
            server.bookings_fixture = [{**BOOKINGS[0], "service_name": recovered_service}]
            try:
                context.set_offline(False)
                page.get_by_text(recovered_service, exact=False).first.wait_for(timeout=15000)
                assert page.get_by_text(SERVICE, exact=False).count() == 0
                assert page.evaluate("window.__reconnectSentinel") == "same-document"
                assert not errors, errors
            finally:
                context.set_offline(False)
                server.bookings_fixture = BOOKINGS
            print("PWA_BROWSER_LIVE_RECONNECT_OK", flush=True)

            # Use two real pages sharing browser storage and service worker.
            # Revocation must hide data on both, survive a cold offline reload,
            # and permit a newly authorized response to restore the snapshot.
            peer = context.new_page()
            peer.goto(url + "/my", wait_until="domcontentloaded")
            peer.get_by_text(SERVICE, exact=False).first.wait_for(timeout=15000)
            server.deny_bookings = True
            try:
                peer.reload(wait_until="domcontentloaded")
                peer.get_by_text("Записи временно недоступны", exact=True).wait_for(timeout=15000)
                page.get_by_text("Записи временно недоступны", exact=True).wait_for(timeout=15000)
                assert page.get_by_text(SERVICE, exact=False).count() == 0
                assert peer.get_by_text(SERVICE, exact=False).count() == 0
                context.set_offline(True)
                peer.reload(wait_until="domcontentloaded")
                peer.get_by_text("Записи временно недоступны", exact=True).wait_for(timeout=15000)
                assert peer.get_by_text(SERVICE, exact=False).count() == 0
            finally:
                context.set_offline(False)
                server.deny_bookings = False
            peer.reload(wait_until="domcontentloaded")
            peer.get_by_text(SERVICE, exact=False).first.wait_for(timeout=15000)
            print("PWA_BROWSER_REVOKED_ACCESS_CROSS_TAB_AND_RECONNECT_OK", flush=True)

            # The same active SW may show a public shell offline, but must
            # never preserve authenticated Growth or Mail HTML. These two
            # loopback responses are synthetic private documents, not live data.
            for path in PRIVATE_PATHS:
                peer.goto(url + path, wait_until="domcontentloaded")
                peer.get_by_text(PRIVATE_MARKER, exact=True).wait_for(timeout=10000)
                assert peer.evaluate("""async paths => {
                    for (const name of await caches.keys()) {
                        const cache = await caches.open(name);
                        for (const req of await cache.keys()) {
                            if (paths.includes(new URL(req.url).pathname)) return false;
                        }
                    }
                    return true;
                }""", list(PRIVATE_PATHS)), "Private workspace navigation entered CacheStorage"
                context.set_offline(True)
                try:
                    peer.reload(wait_until="domcontentloaded")
                    peer.get_by_role("heading", name="Нет соединения с ServGo").wait_for(timeout=10000)
                    assert peer.get_by_text(PRIVATE_MARKER, exact=True).count() == 0
                finally:
                    context.set_offline(False)
            context.close()
            print("PWA_BROWSER_PRIVATE_WORKSPACES_NOT_CACHED_OK", flush=True)

            # Isolated owner: failed payment checking must not trap the schedule,
            # and signing out must invalidate the shared cookie and new-tab auth.
            owner = browser.new_context(viewport={"width": 390, "height": 844})
            owner.add_cookies([{"name": "sg_shared", "value": "slow", "url": url, "httpOnly": True}])
            owner_page = owner.new_page()
            owner_errors = []
            owner_page.on("pageerror", lambda exc: owner_errors.append(str(exc)))
            owner_api = []
            owner_page.on("response", lambda response: owner_api.append({
                "url": response.url.split("?", 1)[0], "status": response.status,
            }) if "/api/" in response.url else None)
            owner_page.goto(url + "/admin/schedule", wait_until="domcontentloaded")
            owner_page.get_by_text("Восстанавливаем вход", exact=False).first.wait_for(timeout=7000)
            assert owner_page.locator("body > .bf-root").count() == 1
            assert owner_page.locator(".bf-tabbar").is_visible()
            assert owner_page.locator(".ds-screen").count() == 0
            assert owner_page.get_by_role("link", name="Профиль", exact=True).count() == 0
            owner_page.wait_for_timeout(3400)
            assert owner_page.url.endswith("/admin/schedule"), "Slow cookie login redirected prematurely"
            try:
                owner_page.get_by_text("Проверка предоплат недоступна", exact=False).first.wait_for(timeout=15000)
            except Exception:
                print("PWA_BROWSER_OWNER_DIAGNOSTICS", json.dumps({
                    "url": owner_page.url,
                    "body": owner_page.locator("body").inner_text()[:1300],
                    "token": owner_page.evaluate("localStorage.getItem('token')"),
                    "role": owner_page.evaluate("localStorage.getItem('userRole')"),
                    "logout": owner_page.locator('button[aria-label="Выйти"]').count(),
                    "cookie": [(c["name"], c["value"]) for c in owner.cookies()],
                    "api": owner_api[-20:],
                    "pageErrors": owner_errors[-10:],
                }, ensure_ascii=False), flush=True)
                raise
            assert owner_page.locator('[role="alertdialog"]').count() == 0, (
                "Failed payment check must not trap schedule behind a modal"
            )
            assert not owner_errors, "Owner schedule raised a JavaScript error: " + repr(owner_errors)
            owner_page.wait_for_function(
                "() => localStorage.getItem('userRole') === 'owner' && "
                "!!document.querySelector('button[aria-label=Выйти]')",
                timeout=15000,
            )
            # The schedule header is re-mounted during its initial data loads.
            # DOM click avoids Playwright's stable-box retry on the detached
            # header; the same real React onClick handler still runs.
            owner_page.evaluate("""() => {
                const button = document.querySelector('button[aria-label="Выйти"]');
                if (!button) throw Error('Schedule logout control missing');
                button.click();
            }""")
            owner_page.wait_for_url(url + "/login", timeout=15000)
            assert not any(cookie["name"] == "sg_shared" for cookie in owner.cookies()), (
                "Logout failed to clear the shared HttpOnly cookie"
            )
            second_tab = owner.new_page()
            second_tab.goto(url + "/admin/schedule", wait_until="domcontentloaded")
            # React Router performs an in-document redirect. Observe both the
            # pathname and logout tombstone instead of waiting for a new
            # document's 'load' event (not required for client-side routing).
            try:
                second_tab.wait_for_function("""() =>
                  location.pathname === '/login' &&
                  localStorage.getItem('token') === null &&
                  localStorage.getItem('servgoExplicitLogout') === '1'
                """, timeout=15000)
            except Exception:
                print("PWA_BROWSER_SECOND_TAB_DIAGNOSTICS", json.dumps({
                    "url": second_tab.url,
                    "body": second_tab.locator("body").inner_text()[:800],
                    "token": second_tab.evaluate("!!localStorage.getItem('token')"),
                    "logout_marker": second_tab.evaluate("localStorage.getItem('servgoExplicitLogout')"),
                }, ensure_ascii=False), flush=True)
                raise
            assert second_tab.evaluate("localStorage.getItem('token')") is None
            assert second_tab.evaluate("localStorage.getItem('servgoExplicitLogout')") == "1"
            print("PWA_BROWSER_LOGOUT_AND_PAYMENT_FAILURE_OK", flush=True)

            # Switching a preselected service inside the same React route must
            # discard a previously selected date/time and preserve SEO source.
            client = browser.new_context(viewport={"width": 390, "height": 844})
            booking_page = client.new_page()
            booking_page.goto(url + "/book/1?service=11&seo_ref=source.signature",
                              wait_until="domcontentloaded")
            booking_page.get_by_text("Выберите удобный день", exact=False).first.wait_for(timeout=15000)
            booking_page.locator(".bf-day:not([disabled])").first.click()
            booking_page.locator(".bf-time").first.wait_for(timeout=10000)
            booking_page.locator(".bf-time").first.click()
            booking_page.get_by_text("Проверьте запись", exact=False).first.wait_for(timeout=10000)
            booking_page.evaluate("""() => {
                window.history.pushState({}, '', '/book/1?service=12&seo_ref=source.signature');
                window.dispatchEvent(new PopStateEvent('popstate', {state: window.history.state}));
            }""")
            booking_page.get_by_text("Выберите удобный день", exact=False).first.wait_for(timeout=15000)
            booking_page.get_by_text("Диагностика 12", exact=False).first.wait_for(timeout=15000)
            assert booking_page.locator(".bf-day[aria-pressed=true]").count() == 0, (
                "Re-entry unexpectedly retained a date from another service"
            )
            booking_page.get_by_role("button", name="Назад").first.click()
            booking_page.wait_for_url(url + "/business/1?seo_ref=source.signature", timeout=10000)
            print("PWA_BROWSER_BOOKING_REENTRY_AND_SEO_REF_OK", flush=True)
            client.close()
            check_lazy_navigation(browser, url)
            check_js_recovery(browser, url)
            check_denied_auth_cleanup(browser, url)
            check_dashboard_recovery(browser, url)
            check_admin_voice(p, url)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice-only", action="store_true")
    main(voice_only=parser.parse_args().voice_only)
