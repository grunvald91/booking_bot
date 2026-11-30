"""Private, opt-in adapter for a self-hosted Reacher verifier.

Verification is evidence of deliverability, not consent or a delivery guarantee.
No SMTP sending, automatic retries, third-party API or raw response storage.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

import httpx

Status = Literal["safe", "risky", "invalid", "unknown"]


@dataclass(frozen=True)
class Verification:
    status: Status
    reason: str


def classify(email: str, data: object) -> Verification:
    if not isinstance(data, dict) or data.get("input") != email:
        return Verification("unknown", "response_mismatch")
    status = data.get("is_reachable")
    if status == "invalid":
        return Verification("invalid", "provider_invalid")
    if status == "risky":
        return Verification("risky", "provider_risky")
    if status != "safe":
        return Verification("unknown", "provider_uncertain")
    smtp, mx, syntax, misc = (data.get(k) for k in ("smtp", "mx", "syntax", "misc"))
    if not all(isinstance(item, dict) for item in (smtp, mx, syntax, misc)):
        return Verification("unknown", "incomplete_evidence")
    if any(smtp.get(k) is True for k in ("is_catch_all", "has_full_inbox", "is_disabled")) or misc.get("is_disposable") is True:
        return Verification("risky", "mailbox_risk")
    if (
        smtp.get("can_connect_smtp") is True
        and smtp.get("is_deliverable") is True
        and all(smtp.get(k) is False for k in ("is_catch_all", "has_full_inbox", "is_disabled"))
        and mx.get("accepts_mail") is True
        and syntax.get("is_valid_syntax") is True
        and misc.get("is_disposable") is False
    ):
        return Verification("safe", "smtp_evidence")
    return Verification("unknown", "incomplete_evidence")


async def verify_email(email: str, *, transport: httpx.AsyncBaseTransport | None = None) -> Verification:
    if os.getenv("SERVGO_MAIL_REACHER_ENABLED") != "1":
        return Verification("unknown", "disabled")
    if (
        not isinstance(email, str) or not 3 <= len(email) <= 254
        or email.count("@") != 1 or email.startswith("@") or email.endswith("@")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in email)
    ):
        return Verification("invalid", "malformed_input")
    try:
        port = int(os.getenv("SERVGO_MAIL_REACHER_PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError("invalid port")
    except ValueError:
        return Verification("unknown", "invalid_configuration")
    try:
        # No public URL, proxy inherited from environment, or redirects.
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=3.0),
            follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            response = await client.post(
                f"http://127.0.0.1:{port}/v1/check_email",
                json={"to_email": email, "check_gravatar": False},
            )
            response.raise_for_status()
            return classify(email, response.json())
    except (httpx.HTTPError, ValueError):
        return Verification("unknown", "service_unavailable")
