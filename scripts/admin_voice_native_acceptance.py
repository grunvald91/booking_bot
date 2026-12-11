"""Bounded production voice smoke. At most two synthetic utterances, no client data,
no contact creation, no booking confirmation. The only persisted business-side
effects are the private scheduling anchor (if missing), isolated dispatcher conversation and ordinary voice telemetry.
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
    return re.fullmatch(r"покаж(?:и|ите)\s+список\s+услуг[.!?]?", value.strip().casefold()) is not None


def recognition_diagnostic(result):
    # Log only the synthetic phrase match and bounded metadata, never arbitrary
    # provider output, dictionary context or a real user's transcript.
    def classify(value):
        if safe_phrase(value):
            return "match"
        if not isinstance(value, str) or not value.strip():
            return "empty"
        return "mismatch"
    reason = result.get("empty_reason")
    if reason not in ("silence", "too_short", "too_long", "stt_error", None):
        reason = "other"
    return {"raw": classify(result.get("raw_text")), "final": classify(result.get("text")),
            "empty": result.get("empty") is True, "empty_reason": reason,
            "cleaned": result.get("cleaned") is True}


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


def remote_smoke():
    import base64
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
    # Query the live Growth database in a read-only transaction. Verify
    # native runtime settings and select ONLY companies not enrolled in Growth.
    # No identifiers, personal data or credentials are printed by this probe.
    def context_inventory(candidates, session=None):
        code = """
import json, sys
from sqlalchemy import select, text, func
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Product, Task
from app.sso.models import StudioBusinessLink, ScheduleBusinessContext, StudioAccountProduct
from app.dispatcher.models import DispatcherConversation
from app.seo.activation import is_enabled
q = json.load(sys.stdin)
s = get_settings()
if not (s.servgo_booking_read_transport == "mcp" and s.servgo_booking_native_tools_enabled
        and s.servgo_booking_mcp_prepare_enabled and s.dispatcher_llm_model == "kimi-2.7"):
    raise SystemExit(2)
with SessionLocal() as db:
    db.execute(text("SET TRANSACTION READ ONLY"))
    rows = []
    for bid in q["ids"]:
        link = db.scalar(select(StudioBusinessLink.product_id).where(StudioBusinessLink.servgo_business_id == bid))
        anchor = db.get(ScheduleBusinessContext, bid)
        row = {"linked": link is not None, "private": anchor is not None}
        if anchor is not None:
            pid = anchor.product_id
            row.update(product_exists=db.get(Product, pid) is not None,
                has_marketing_binding=db.scalar(select(func.count()).select_from(StudioBusinessLink).where(StudioBusinessLink.product_id==pid)) != 0,
                has_account_binding=db.scalar(select(func.count()).select_from(StudioAccountProduct).where(StudioAccountProduct.product_id==pid)) != 0,
                task_count=db.scalar(select(func.count()).select_from(Task).where(Task.product_id==pid)),
                seo_enabled=is_enabled(db,pid))
            if q["account"]:
                row["conversation_exists"] = db.scalar(select(func.count()).select_from(DispatcherConversation).where(
                    DispatcherConversation.product_id==pid,DispatcherConversation.account==q["account"])) == 1
        rows.append(row)
    print(json.dumps(rows))
"""
        result = subprocess.run(["docker", "exec", "-i", "ai-growth-os-api-1", "python", "-c", code],
            input=json.dumps({"ids":candidates,"account":session}), text=True, capture_output=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError("Live context inventory or native runtime check failed")
        rows = json.loads(result.stdout)
        if not isinstance(rows,list) or len(rows) != len(candidates):
            raise RuntimeError("Invalid live context inventory")
        return rows

    # Keep candidate discovery bounded. No company with a Growth link can
    # accidentally satisfy this regression.
    scoped = ids[:8]
    inventory = context_inventory(scoped)
    ids = [bid for bid,row in zip(scoped,inventory) if row["linked"] is False]
    if not ids:
        raise RuntimeError("No owner-authorized unlinked company in bounded scope")
    # Reuse the anchor from the previous production acceptance when possible.
    before_by_id = dict(zip(scoped,inventory))
    ids.sort(key=lambda bid: not before_by_id[bid]["private"])
    print("voice_runtime=mcp_native_kimi27_verified", flush=True)
    print("voice_unlinked_candidates="+str(len(ids)), flush=True)
    envelope = json.loads(sys.stdin.buffer.read(1_500_001))
    run = envelope.get("run")
    if not isinstance(run, str) or not re.fullmatch(r"[0-9]+-[0-9]+", run):
        raise RuntimeError("Invalid run identifier")
    samples = envelope.get("samples")
    if not isinstance(samples,list) or len(samples) != 2:
        raise RuntimeError("Invalid synthetic sample count")
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    business = None
    catalogue = None
    previous = None
    for candidate in ids[:8]:
        code, result = call(api, "/internal/studio/booking-options",
                            query={"user_id": actor, "business_id": candidate}, headers=internal)
        if code != 200 or not isinstance(result, dict) or not result.get("services") or not result.get("resources"):
            print("voice_candidate=unusable_catalogue", flush=True)
            continue
        if result.get("business_id") != candidate or result.get("timezone") != "Europe/Moscow":
            raise RuntimeError("Unexpected catalogue scope")
        session = str(uuid.uuid5(uuid.NAMESPACE_URL, "servgo-admin-voice-unlinked-diagnostic-p12.4:" + run + ":" + str(candidate)))
        surface = {"session_id": session, "selected_date": today.isoformat()}
        if token:
            origin = public
            dispatch = "/api/admin/schedule/dispatch/"
            dispatch_headers = {"Authorization": "Bearer " + token}
            query = {"business_id": candidate}
            capability = require("booking_capability", public, "/api/admin/schedule/voice/capability",
                                 query=query, headers=dispatch_headers)
            if capability.get("configured") is not True:
                raise RuntimeError("Booking voice capability disabled")
        else:
            origin = public
            dispatch = "/studio/admin-schedule/service/"
            dispatch_headers = internal
            query = None
            surface.update(user_id=actor, business_id=candidate)
        state_code, state_result = call(origin, dispatch + "state", query=query,
                                        headers=dispatch_headers, body=surface, timeout=30)
        print("voice_candidate_state_http="+str(state_code), flush=True)
        if state_code == 409:
            print("voice_candidate=private_context_state_conflict", flush=True)
            continue
        if state_code != 200 or not isinstance(state_result, dict) or not isinstance(state_result.get("messages"),list):
            raise RuntimeError("Unexpected dispatcher state response")
        business, catalogue, previous = candidate, result, state_result
        break
    if business is None:
        raise RuntimeError("No unlinked company with a usable catalogue and state HTTP 200")
    account = f"admin-schedule:{actor}:{business}:{uuid.UUID(session).hex}"
    after = context_inventory([business], account)[0]
    def verify_private(row):
        if (row["linked"] is not False or row["private"] is not True
                or row.get("product_exists") is not True
                or row.get("has_marketing_binding") is not False
                or row.get("has_account_binding") is not False
                or row.get("task_count") != 0 or row.get("seo_enabled") is not False
                or row.get("conversation_exists") is not True):
            raise RuntimeError("Unexpected private scheduling context or marketing side effect")
    verify_private(after)
    print("voice_private_context="+("reused" if before_by_id[business]["private"] else "created")+
          ";marketing_link=false;seo=false;tasks=0;conversation=true", flush=True)
    print("voice_catalogue_scope=verified explicit_business=" + str(bool(explicit)).lower(), flush=True)
    print("voice_browser_relay=" + ("authenticated" if token else "not_tested_no_smoke_bearer"), flush=True)

    def dispatch_call(stage, operation, values):
        return require(stage, origin, dispatch + operation, query=query,
                       headers=dispatch_headers, body={**surface, **values}, timeout=90)

    print("voice_smoke_stage=state http=200", flush=True)
    messages = previous.get("messages")
    if not isinstance(messages, list):
        raise RuntimeError("Invalid dispatcher state")
    if messages and any(m.get("role") == "user" for m in messages):
        raise RuntimeError("Unexpected prior diagnostic conversation; no replay")
    if token:
        voice_path = "/api/admin/schedule/voice/dictate"
        voice_query = query
        voice_headers = dispatch_headers
    else:
        voice_path = "/studio/voice/service/dictate"
        voice_query = None
        voice_headers = {"X-Voice-Key": voice}
    recognized_text = None
    for sample, expected in zip(samples, ("wav", "webm")):
        if sample.get("format") != expected:
            raise RuntimeError("Invalid synthetic sample format")
        audio = base64.b64decode(sample["audio"], validate=True)
        duration = sample["duration_ms"]
        if not 1000 < len(audio) <= 512_000 or type(duration) is not int or not 300 <= duration <= 6000:
            raise RuntimeError("Invalid bounded synthetic audio")
        if expected == "wav":
            with wave.open(io.BytesIO(audio), "rb") as wav:
                if abs(round(wav.getnframes()*1000/wav.getframerate())-duration)>2:
                    raise RuntimeError("Synthetic WAV duration mismatch")
        boundary = uuid.uuid4().hex
        fields = {"duration_ms": str(duration)}
        if token:
            fields["selected_date"] = today.isoformat()
        else:
            fields.update(user=f"servgo:{actor}", language="ru",
                          context=json.dumps(["Речь администратора в расписании. Сохраняй числа, имена и отрицания, не добавляй недостающие данные."]))
        payload = bytearray()
        for name,value in fields.items():
            payload.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        mime = "audio/wav" if expected == "wav" else "audio/webm"
        payload.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="synthetic.{expected}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
        payload.extend(audio)
        payload.extend(f'\r\n--{boundary}--\r\n'.encode())
        code, result = call(public, voice_path, query=voice_query,
                            headers={**voice_headers,"Content-Type":"multipart/form-data; boundary="+boundary},
                            raw=bytes(payload),timeout=100)
        print(f"voice_recognize_sample={expected} http={code}", flush=True)
        if code != 200 or not isinstance(result,dict):
            continue
        diag = recognition_diagnostic(result)
        print("voice_recognition_diagnostic="+json.dumps({"format":expected,**diag}),flush=True)
        if not diag["empty"] and diag["final"] == "match" and (token or diag["raw"] == "match"):
            recognized_text = result["text"]
            break
    # If speech failed, independently test only the known read-only command
    # as text. Never send an unexpected transcript and never mark voice passed.
    speech_ok = recognized_text is not None
    print("voice_recognition="+("verified" if speech_ok else "failed"),flush=True)
    mode = "voice" if speech_ok else "text"
    reply = dispatch_call("voice_dispatch" if speech_ok else "text_dispatch_control", "messages", {
        "text": recognized_text if speech_ok else "Покажи список услуг",
        "mode": mode, "client_key": str(uuid.uuid5(uuid.UUID(session), mode))})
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
    empty = any("нет подтверждённых свободных вариантов" in str(m.get("text","")).casefold()
                for m in slot_result.get("messages",[]) if m.get("role")=="assistant")
    if not tables and not empty:
        raise RuntimeError("Dispatcher did not return verified availability or explicit no-slots result")
    print("voice_slots_result=" + ("table" if tables else "no_slots") + " reference_slot_count=" + str(slots), flush=True)
    verify_private(context_inventory([business], account)[0])
    print("voice_private_context_after=verified;marketing_link=false;seo=false;tasks=0", flush=True)
    print("voice_smoke=read_only_complete booking_confirmation_sent=false speech_verified="+str(speech_ok).lower(), flush=True)
    if not speech_ok:
        raise RuntimeError("Dispatcher control passed but synthetic speech was not verified")


def main():
    import base64
    import json
    import wave
    source = "\n".join(inspect.getsource(fn) for fn in (safe_phrase, recognition_diagnostic, service_choice, remote_smoke)) + """
try:
    remote_smoke()
except Exception as error:
    print(str(error) if type(error) is RuntimeError else type(error).__name__, flush=True)
    raise SystemExit(1) from None
"""
    with tempfile.TemporaryDirectory() as tmp:
        samples = []
        for fmt,voice,speed in (("wav","ru",125),("webm","ru+f3",155)):
            path = Path(tmp) / (fmt + ".wav")
            subprocess.run(["espeak-ng","-v",voice,"-s",str(speed),"-w",str(path),"Покажи список услуг"],
                           check=True,timeout=20)
            padded = Path(tmp) / (fmt+"-padded.wav")
            subprocess.run(["ffmpeg","-v","error","-y","-i",str(path),"-af","adelay=250,apad=pad_dur=0.25",
                            "-ar","16000","-ac","1","-c:a","pcm_s16le",str(padded)],check=True,timeout=20)
            with wave.open(str(padded),"rb") as wav:
                duration=round(wav.getnframes()*1000/wav.getframerate())
            output=padded
            if fmt=="webm":
                output=Path(tmp)/"synthetic.webm"
                subprocess.run(["ffmpeg","-v","error","-y","-i",str(padded),"-c:a","libopus",
                                "-b:a","32k",str(output)],check=True,timeout=20)
            audio=output.read_bytes()
            if not 1000<len(audio)<=512_000 or not 300<=duration<=6000:
                raise RuntimeError("Synthetic sample exceeds smoke limit")
            samples.append({"format":fmt,"duration_ms":duration,"audio":base64.b64encode(audio).decode("ascii")})
        envelope=json.dumps({"run":os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"],
                             "samples":samples}).encode()
        with connect(os.environ.get("SERVGO_PASSWORD", "")) as ssh:
            probe(ssh, running=True, routes=True)
            stdin, stdout, _ = ssh.exec_command("python3 -c " + shlex.quote(source), timeout=540)
            stdin.write(envelope)
            stdin.flush()
            stdin.channel.shutdown_write()
            for line in stdout:
                print(line.rstrip(), flush=True)
            if stdout.channel.recv_exit_status():
                raise SystemExit("Authorized voice smoke did not fully pass")


if __name__ == "__main__":
    main()
