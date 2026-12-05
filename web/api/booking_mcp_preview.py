"""Sealed previews bridge the agent and a future trusted approval host.

The opaque reference is authenticated encryption, not an authorization token.
No raw fingerprint or selection metadata is returned outside the server.
Confirmation is handled separately by the trusted host endpoint; it is not an MCP tool.
"""
import hashlib
import hmac
import json
import os
import time
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from .booking_contract import BOOKING_OPERATIONS

PREPARE_TO_CONFIRM = {
    "prepare_booking": "confirm_booking",
    "prepare_reschedule": "confirm_reschedule",
    "prepare_cancellation": "confirm_cancellation",
    "prepare_service_change": "confirm_service_change",
}
OPERATIONS = {op.name: op for op in BOOKING_OPERATIONS}
MAX_REFERENCE_LENGTH = 4096


def _cipher():
    key = os.getenv("BOOKING_MCP_PREVIEW_KEY", "")
    try:
        if not key or key in (os.getenv("BOOKING_MCP_SIGNING_KEY"), os.getenv("STUDIO_INTERNAL_KEY"),
                              os.getenv("JWT_SECRET"), os.getenv("BOOKING_MCP_APPROVAL_KEY")):
            raise ValueError
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeError):
        raise HTTPException(503, "Booking preview encryption is not configured") from None


def public_preview_schema(op):
    schema = op.output_model.model_json_schema()
    schema["properties"].pop("fingerprint")
    schema["required"].remove("fingerprint")
    schema["properties"]["operation_ref"] = {
        "type": "string", "maxLength": MAX_REFERENCE_LENGTH,
        "description": "Opaque reference for the trusted approval host. Not an approval or booking receipt."
    }
    schema["required"].append("operation_ref")
    return schema


def _display_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def displayed_digest(reference, displayed):
    if not isinstance(displayed, dict) or displayed.get("operation_ref") != reference:
        raise ValueError("The exact displayed preview is required")
    return _display_digest({k: v for k, v in displayed.items() if k != "operation_ref"})


def seal_preview(op, user_id, business_id, selection, preview):
    if op.name not in PREPARE_TO_CONFIRM or preview.business_id != business_id:
        raise HTTPException(409, "Unexpected booking preview")
    values = selection.model_dump(mode="json")
    public = preview.model_dump(mode="json")
    # Check that the signed preview actually describes the requested selection.
    target = public if op.name == "prepare_booking" else public.get("new", public["old"])
    if (any(target.get(key) != value for key, value in values.items())
            or (op.name != "prepare_booking" and public["old"]["booking_id"] != values["booking_id"])):
        raise HTTPException(409, "Unexpected booking preview parameters")
    expiry = public["expires_at"]
    now = int(time.time())
    if not now < expiry <= now + 660:
        raise HTTPException(409, "Unexpected preview lifetime")
    commit = OPERATIONS[PREPARE_TO_CONFIRM[op.name]].input_model.model_validate({
        **values, "fingerprint": public.pop("fingerprint"),
        "expires_at": expiry, "request_id": uuid4().hex,
    })
    envelope = {
        "v": 1, "actor": user_id, "business": business_id,
        "operation": op.name, "commit": commit.model_dump(mode="json"),
        "display_digest": _display_digest(public),
    }
    reference = _cipher().encrypt(json.dumps(envelope, separators=(",", ":")).encode()).decode("ascii")
    if len(reference) > MAX_REFERENCE_LENGTH:
        raise HTTPException(409, "Unexpected preview size")
    return {**public, "operation_ref": reference}


def resolve_preview(reference, user_id, business_id, *, display_digest=None):
    """Private host-side decoding only, not a permission check or a write.

    The separate approval endpoint must authenticate the user independently,
    bind explicit approval to this exact reference, and call the existing
    BookingBot confirmation/receipt handlers. The original request_id
    is stable across retries. The existing handler remains responsible
    for checking expiry, fingerprint, permissions and idempotent receipts.
    """
    if not isinstance(reference, str) or not 1 <= len(reference) <= MAX_REFERENCE_LENGTH:
        raise HTTPException(422, "Invalid booking preview reference")
    cipher = _cipher()
    try:
        data = json.loads(cipher.decrypt(reference.encode("ascii")))
        if (data["v"] != 1 or data["actor"] != user_id or data["business"] != business_id
                or data["operation"] not in PREPARE_TO_CONFIRM):
            raise ValueError
        if display_digest is not None:
            if not isinstance(display_digest, str) or not hmac.compare_digest(data["display_digest"], display_digest):
                raise ValueError
        operation = OPERATIONS[PREPARE_TO_CONFIRM[data["operation"]]]
        commit = operation.input_model.model_validate(data["commit"])
    except (InvalidToken, ValueError, UnicodeError, KeyError, TypeError):
        raise HTTPException(403, "Invalid booking preview reference") from None
    return operation, commit
