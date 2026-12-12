"""Defensive anti-spam gate for public business-intake forms.

ALTCHA v1-compatible SHA-256 proof; no third-party service or browser tracking.
This is friction for automated submissions, not identity or phone ownership proof.
One web process hosts the forms; a restart drops pending challenges, which can be
requested again. Bounds protect process memory even under sustained requests.
"""
import base64
import binascii
from collections import deque
import hashlib
import hmac
import json
import re
import secrets
import time

from aiohttp import web

DEFAULT_RECIPIENT = "grunvaldlab@gmail.com"
MAX_NUMBER = 12000
TTL = 600
ORIGINS = {"https://promo.servgo.ru", "https://servgo.ru"}
PROOF_ERROR = "Подтвердите проверку «Я не робот» ещё раз."


def phone_contact(value):
    if not isinstance(value, str) or not re.fullmatch(r"[+\d().\s-]{7,40}", value, re.ASCII):
        return False
    digits = re.sub(r"\D", "", value)
    return 8 <= len(digits) <= 15 and len(set(digits)) >= 3


def email_contact(value):
    return isinstance(value, str) and len(value) <= 160 and bool(re.fullmatch(
        r"[a-z0-9.!#$%&'*+/=?^_{}|~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
        r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", value, re.I | re.ASCII))


def preferred_contact(fields):
    setup = fields.get("Контакт для настройки", "")
    email = fields.get("Email для связи", "")
    phone = fields.get("Телефон для клиентов", "")
    if phone_contact(setup) or email_contact(setup) or re.fullmatch(
        r"(?:@|https://t\.me/)[a-zA-Z][a-zA-Z0-9_]{3,30}[a-zA-Z0-9]", setup
    ):
        return setup
    if email_contact(email):
        return email
    return phone if phone_contact(phone) else ""


def fail(message, status, code="intake_verification"):
    headers = {"Cache-Control": "no-store"}
    if status == 429:
        headers["Retry-After"] = "60"
    return web.json_response({"error": message, "code": code}, status=status, headers=headers)


def contact_key(value):
    value = value.strip().casefold()
    if phone_contact(value):
        return re.sub(r"\D", "", value)[-10:]
    return value.removeprefix("https://t.me/").removeprefix("@")


class IntakeGuard:
    def __init__(self):
        self.key = secrets.token_bytes(32)
        self.pending = {}
        self.issued = deque()
        self.accepted = deque()
        self.recent_contacts = {}

    @staticmethod
    def _trim(queue, cutoff):
        while queue and queue[0] <= cutoff:
            queue.popleft()

    async def challenge(self, request):
        scope = request.query.get("scope")
        if scope not in {"lead", "onboarding"} or request.headers.get("Origin", "") not in ORIGINS | {""}:
            return fail("Недопустимый источник проверки.", 403)
        now = time.monotonic()
        self._trim(self.issued, now - 60)
        while self.pending and next(iter(self.pending.values()))[0] <= now:
            del self.pending[next(iter(self.pending))]
        if len(self.issued) >= 90 or len(self.pending) >= 1000:
            return fail("Сервис проверки занят. Повторите через минуту.", 429)
        self.issued.append(now)
        salt = secrets.token_hex(18)
        number = secrets.randbelow(MAX_NUMBER) + 1
        challenge = hashlib.sha256(f"{salt}{number}".encode()).hexdigest()
        signature = hmac.new(self.key, challenge.encode(), hashlib.sha256).hexdigest()
        self.pending[salt] = (now + TTL, scope, number, challenge, signature)
        return web.json_response(
            dict(algorithm="SHA-256", salt=salt, challenge=challenge, signature=signature, maxnumber=MAX_NUMBER),
            headers={"Cache-Control": "no-store"},
        )

    def verify(self, request, encoded, scope, contact):
        if request.headers.get("Origin", "") not in ORIGINS | {""}:
            return fail("Недопустимый источник заявки.", 403)
        if not isinstance(encoded, str) or not 1 <= len(encoded) <= 2048:
            return fail(PROOF_ERROR, 400)
        try:
            proof = json.loads(base64.b64decode(encoded, validate=True))
        except (ValueError, UnicodeDecodeError, binascii.Error):
            return fail(PROOF_ERROR, 400)
        if not isinstance(proof, dict) or proof.get("algorithm") != "SHA-256":
            return fail(PROOF_ERROR, 400)
        salt = proof.get("salt")
        if not isinstance(salt, str):
            return fail(PROOF_ERROR, 400)
        stored = self.pending.get(salt)
        now = time.monotonic()
        number = proof.get("number")
        if (not stored or stored[0] <= now or stored[1] != scope or type(number) is not int
            or number != stored[2] or proof.get("challenge") != stored[3]
            or proof.get("signature") != stored[4]):
            return fail(PROOF_ERROR, 400)
        # Verification and consumption happen with no await between them.
        del self.pending[salt]
        self._trim(self.accepted, now - 60)
        while self.recent_contacts and next(iter(self.recent_contacts.values())) <= now - 60:
            del self.recent_contacts[next(iter(self.recent_contacts))]
        key = hmac.new(self.key, contact_key(contact).encode(), hashlib.sha256).hexdigest()
        if len(self.accepted) >= 16 or key in self.recent_contacts:
            return fail("Отправка уже была недавно. Повторите через минуту.", 429, "intake_rate")
        self.recent_contacts[key] = now
        self.accepted.append(now)
        return None
