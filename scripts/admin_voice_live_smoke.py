"""Bounded production voice smoke. One synthetic utterance, no client data,
no contact creation, no booking confirmation. The only persisted business-side
effects are the isolated dispatcher conversation and ordinary voice telemetry.
"""
from __future__ import annotations

import inspect
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from scripts.deploy_business_creation_and_reminders import connect
from scripts.deploy_admin_schedule_voice import probe


def safe_phrase(value):
    import re
    if not isinstance(value, str) or len(value) > 100:
        return False
    return re.fullmatch(r"покаж(?:и|ите) список услуг[.!?]?", value.strip().casefold()) is not None


def service_choice(messages, allowed_ids):
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        blocks = message.get("blocks") or []
        if not any(b.get("type") == "table" and b.get("rows") for b in blocks):
            continue
        for block in blocks:
            if block.get("type") != "chips":
                continue
            for chip in block.get("items", []):
                params = chip.get("params") or {}
                service = str(params.get("service_id", ""))
                if chip.get("capability") == "find_booking_options" and service.isdecimal() and int(service) in allowed_ids:
                    return int(service)
    raise RuntimeError("Dispatcher did not return a verified catalogue choice")


def classify_candidate_state(status, state, *, explicit=False):
    if status == 409:
        if explicit:
            raise RuntimeError("Explicit smoke company has no unique Growth link")
        return False
    if status != 200 or not isinstance(state, dict) or not isinstance(state.get("messages"), list):
        raise RuntimeError("Candidate dispatcher authorization or state failed")
    return True


def remote_smoke():
    import hashlib
    import io
    import json
    from datetime import datetime, timedelta
    from pathlib import Path
    import re
    import subprocess
    import sys
    import urllib.error
    import urllib.parse
    import urllib.request
    import uuid
    import wave
    from zoneinfo import ZoneInfo

    pid = subprocess.check_output(
        ["systemctl", "show", "-p", "MainPID", "--value", "booking-web-api.service"], text=True).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError("Booking API process not running")
    env = dict(item.split(b"=", 1) for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if b"=" in item)
    key = env.get(b"STUDIO_INTERNAL_KEY", b"").decode("ascii")
    voice = env.get(b"VOICE_API_KEY", b"").decode("ascii")
    actor = env.get(b"SERVGO_VOICE_SMOKE_USER_ID") or env.get(b"SERVGO_MAIL_OWNER_USER_ID", b"")
    explicit = env.get(b"SERVGO_VOICE_SMOKE_BUSINESS_ID", b"")
    token = env.get(b"SERVGO_VOICE_SMOKE_BEARER", b"").decode("ascii")
    if len(key) < 32 or len(voice) < 32 or not actor.isdigit() or int(actor) <= 0:
        raise RuntimeError("Configured owner or interservice credentials unavailable")
    if explicit and (not explicit.isdigit() or int(explicit) <= 0):
        raise RuntimeError("Invalid configured smoke company")
    actor = int(actor)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    def call(origin, path, *, query=None, headers=None, body=None, raw=None, timeout=30):
        if query:
            path += "?" + urllib.parse.urlencode(query)
        headers = {"Accept": "application/json", "Cache-Control": "no-store", **(headers or {})}
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(origin + path, data=raw, headers=headers)
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status != 200:
                return response.status, None
            if response.headers.get_content_type() != "application/json":
                raise RuntimeError("Unexpected response type")
            data = response.read(1_000_001)
            if len(data) > 1_000_000:
                raise RuntimeError("Oversized smoke response")
            return 200, json.loads(data)

    def require(stage, *args, **kwargs):
        code, result = call(*args, **kwargs)
        print(f"voice_smoke_stage={stage} http={code}", flush=True)
        if code != 200 or not isinstance(result, (dict, list)):
            raise RuntimeError("Smoke step failed: " + stage)
        return result

    api, public = "http://127.0.0.1:8000", "https://servgo.ru"
    internal = {"X-Studio-Key": key}
    # Verify the currently served frontend includes both the relay client and
    # the gesture UI, not just some stale matching source file on disk.
    dist = Path("/opt/booking_bot/web/frontend/dist")
    assets = json.loads((dist / "offline-assets.json").read_text())
    markers = [b"/admin/schedule/voice/capability", "Отпустите для отмены".encode()]
    found = set()
    for path in assets:
        if not isinstance(path, str) or not re.fullmatch(r"/assets/[A-Za-z0-9_.-]+\.js", path):
            continue
        local = dist / path.lstrip("/")
        if not local.is_file() or local.stat().st_size > 8_000_000:
            continue
        data = local.read_bytes()
        matches = {i for i, marker in enumerate(markers) if marker in data}
        if not matches - found:
            continue
        request = urllib.request.Request(public + path, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
        with opener.open(request, timeout=15) as response:
            served = response.read(8_000_001)
            if response.status != 200 or hashlib.sha256(served).digest() != hashlib.sha256(data).digest():
                raise RuntimeError("Served frontend asset differs from the active release")
        found |= matches
        if len(found) == len(markers):
            break
    print("voice_frontend_live_markers=" + str(len(found)) + "/" + str(len(markers)), flush=True)
    if len(found) != len(markers):
        raise RuntimeError("Active frontend does not contain the new voice UI")

    companies = require("owner_scope", api, "/internal/studio/businesses",
                        query={"user_id": actor}, headers=internal)
    if not isinstance(companies, list):
        raise RuntimeError("Invalid company list")
    ids = sorted({row["id"] for row in companies if isinstance(row, dict)
                  and type(row.get("id")) is int and row["id"] > 0
                  and row.get("role") in ("owner", "co_owner")})
    if explicit:
        if int(explicit) not in ids:
            raise RuntimeError("Configured smoke business is not owned by actor")
        ids = [int(explicit)]
    if not ids:
        raise RuntimeError("No authorized owner company")
    # A BookingBot catalogue does not imply a Growth company link. Probe
    # state before any model call. HTTP 409 is the explicit link conflict
    # from Growth; never silently skip authorization or transport errors.
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    session = str(uuid.uuid5(uuid.NAMESPACE_URL, "servgo-admin-voice-smoke-v1:" + today.isoformat()))
    surface = {"session_id": session, "selected_date": today.isoformat()}
    business = None
    catalogue = None
    conflicts = 0
    eligible = 0
    for candidate in ids[:5]:
        code, result = call(api, "/internal/studio/booking-options",
                            query={"user_id": actor, "business_id": candidate}, headers=internal)
        if code != 200 or not isinstance(result, dict) or not result.get("services") or not result.get("resources"):
            if explicit:
                raise RuntimeError("Explicit smoke company has no eligible catalogue")
            continue
        if result.get("business_id") != candidate or result.get("timezone") != "Europe/Moscow":
            raise RuntimeError("Unexpected catalogue scope")
        eligible += 1
        status, state = call(public, "/studio/admin-schedule/service/state", headers=internal,
                             body={**surface, "user_id": actor, "business_id": candidate})
        print("voice_candidate_link_http=" + str(status), flush=True)
        if not classify_candidate_state(status, state, explicit=bool(explicit)):
            conflicts += 1
            continue
        business, catalogue = candidate, result
        break
    print("voice_candidate_catalogues=" + str(eligible) + " link_conflicts=" + str(conflicts), flush=True)
    if business is None:
        raise RuntimeError("No eligible uniquely linked company in bounded owner scope")
    print("voice_catalogue_scope=verified explicit_business=" + str(bool(explicit)).lower(), flush=True)
    # A configured existing browser token is optional, never mint a JWT or
    # bypass normal user authentication. Otherwise verify actual Growth service
    # endpoints with the existing server-to-server identity.
    if token:
        origin = public
        dispatch = "/api/admin/schedule/dispatch/"
        dispatch_headers = {"Authorization": "Bearer " + token}
        query = {"business_id": business}
        capability = require("booking_capability", public, "/api/admin/schedule/voice/capability",
                             query=query, headers=dispatch_headers)
        if capability.get("configured") is not True:
            raise RuntimeError("Booking voice capability disabled")
    else:
        origin = public
        dispatch = "/studio/admin-schedule/service/"
        dispatch_headers = internal
        query = None
        surface.update(user_id=actor, business_id=business)
    print("voice_browser_relay=" + ("authenticated" if token else "not_tested_no_smoke_bearer"), flush=True)

    def dispatch_call(stage, operation, values):
        return require(stage, origin, dispatch + operation, query=query,
                       headers=dispatch_headers, body={**surface, **values}, timeout=90)

    previous = dispatch_call("state", "state", {})
    messages = previous.get("messages")
    if not isinstance(messages, list):
        raise RuntimeError("Invalid dispatcher state")
    voice_messages = [m for m in messages if m.get("role") == "user" and m.get("mode") == "voice"]
    if voice_messages:
        if len(voice_messages) != 1 or not safe_phrase(voice_messages[0].get("text")):
            raise RuntimeError("Unexpected prior smoke conversation; no replay")
        text = voice_messages[0]["text"]
        print("voice_recognition=reused_prior_test_no_new_model_call", flush=True)
        reply = previous
    else:
        audio = sys.stdin.buffer.read(512_001)
        if not 1000 < len(audio) <= 512_000:
            raise RuntimeError("Invalid bounded synthetic audio size")
        with wave.open(io.BytesIO(audio), "rb") as wav:
            duration = round(wav.getnframes() * 1000 / wav.getframerate())
        if not 300 <= duration <= 6000:
            raise RuntimeError("Invalid synthetic audio duration")
        boundary = uuid.uuid4().hex
        fields = {"duration_ms": str(duration)}
        if token:
            voice_path = "/api/admin/schedule/voice/dictate"
            voice_query = query
            voice_headers = dispatch_headers
            fields["selected_date"] = today.isoformat()
        else:
            voice_path = "/studio/voice/service/dictate"
            voice_query = None
            voice_headers = {"X-Voice-Key": voice}
            fields.update(user=f"servgo:{actor}", language="ru",
                          context=json.dumps(["Речь администратора в расписании. Сохраняй числа, имена и отрицания, не добавляй недостающие данные."]))
        payload = bytearray()
        for name, value in fields.items():
            payload.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        payload.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="synthetic.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode())
        payload.extend(audio)
        payload.extend(f'\r\n--{boundary}--\r\n'.encode())
        recognized = require("recognize", public, voice_path, query=voice_query,
                             headers={**voice_headers, "Content-Type": "multipart/form-data; boundary=" + boundary},
                             raw=bytes(payload), timeout=100)
        text = recognized.get("text")
        if recognized.get("empty") or not safe_phrase(text):
            raise RuntimeError("Synthetic recognition differs from the permitted read-only phrase")
        cleaned = recognized.get("cleaned")
        print("voice_recognition=verified normalization=" +
              ("applied" if cleaned is True else "not_applied" if cleaned is False else "not_reported_by_relay"), flush=True)
        reply = dispatch_call("voice_dispatch", "messages", {
            "text": text, "mode": "voice",
            "client_key": str(uuid.uuid5(uuid.UUID(session), "voice"))})
    messages = reply.get("messages")
    if not isinstance(messages, list):
        raise RuntimeError("Missing voice dispatcher response")
    if any(b.get("type") == "confirm" for m in messages for b in m.get("blocks") or []):
        raise RuntimeError("Unexpected confirmation; no action approved")
    allowed = {s["id"] for s in catalogue["services"] if type(s.get("id")) is int}
    service = service_choice(messages, allowed)
    print("voice_dispatch_catalogue=verified", flush=True)
    day = (today + timedelta(days=1)).isoformat()
    availability = require("booking_slot_reference", api, "/internal/studio/booking-options",
                           query={"user_id": actor, "business_id": business, "service_id": service, "day": day},
                           headers=internal)
    if availability.get("business_id") != business or availability.get("service_id") != service or availability.get("day") != day:
        raise RuntimeError("Unexpected reference availability scope")
    slot_result = dispatch_call("dispatcher_slots", "messages", {
        "mode": "text", "text": "", "client_key": str(uuid.uuid5(uuid.UUID(session), "slots")),
        "chip": {"label": "Проверка свободных слотов", "capability": "find_booking_options",
                 "params": {"service_id": str(service), "day": day}}})
    blocks = [b for m in slot_result.get("messages", []) if m.get("role") == "assistant" for b in m.get("blocks") or []]
    if any(b.get("type") == "confirm" for b in blocks):
        raise RuntimeError("Unexpected confirmation; no action approved")
    slots = sum(len(row.get("times") or []) for row in availability.get("slots", []))
    tables = [b for b in blocks if b.get("type") == "table" and "Варианты начала" in b.get("columns", []) and b.get("rows")]
    # Availability may change during the read; never claim an exact reserved
    # time or fail merely because a real slot was taken between requests.
    empty = any(b.get("type") == "text" and "нет подтверждённых свободных вариантов" in b.get("text", "").casefold() for b in blocks)
    if not tables and not empty:
        raise RuntimeError("Dispatcher did not return verified availability or explicit no-slots result")
    print("voice_slots_result=" + ("table" if tables else "no_slots") + " reference_slot_count=" + str(slots), flush=True)
    print("voice_smoke=read_only_complete booking_confirmation_sent=false", flush=True)


def main():
    source = "\n".join(inspect.getsource(fn) for fn in (safe_phrase, service_choice, classify_candidate_state, remote_smoke)) + """
try:
    remote_smoke()
except Exception as error:
    print(str(error) if type(error) is RuntimeError else type(error).__name__, flush=True)
    raise SystemExit(1) from None
"""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic.wav"
        subprocess.run(["espeak-ng", "-v", "ru", "-s", "145", "-w", str(path), "Покажи список услуг"],
                       check=True, timeout=20)
        audio = path.read_bytes()
        if len(audio) > 512_000:
            raise RuntimeError("Synthetic audio exceeds smoke limit")
        with connect(os.environ.get("SERVGO_PASSWORD", "")) as ssh:
            probe(ssh, running=True, routes=True)
            stdin, stdout, _ = ssh.exec_command("python3 -c " + shlex.quote(source), timeout=360)
            stdin.write(audio)
            stdin.flush()
            stdin.channel.shutdown_write()
            for line in stdout:
                print(line.rstrip(), flush=True)
            if stdout.channel.recv_exit_status():
                raise SystemExit("Authorized voice smoke did not fully pass")


if __name__ == "__main__":
    main()
