"""Explicit enrollment scopes. A guest booking token is not an account credential."""
from urllib.parse import urlsplit


ACCOUNT_SCOPE = "account"
LEGACY_SCOPE = "legacy"


def booking_scope(booking_id: int) -> str:
    return f"booking:{int(booking_id)}"


def client_scopes(bookings) -> set[str]:
    return {ACCOUNT_SCOPE, *(booking_scope(b.id) for b in bookings)}


def trusted_push_endpoint(raw: str) -> bool:
    # Browser push providers, not arbitrary outbound URLs. Strict host/port,
    # credentials and control characters checks also cover legacy DB rows.
    if not raw or any(c.isspace() or ord(c) < 32 for c in raw) or "\\" in raw:
        return False
    try:
        url = urlsplit(raw)
        host = url.hostname or ""
        if url.scheme != "https" or url.username is not None or url.password is not None or url.port not in (None, 443) or url.fragment:
            return False
        return (host in {"fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
                or host.endswith(".push.apple.com") or host.endswith(".notify.windows.com"))
    except ValueError:
        return False
