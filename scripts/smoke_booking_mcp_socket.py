"""Read-only socket smoke: initialize, reject missing/wrong credentials.

Uses a synthetic scope solely for protocol initialization, never lists tools
or accesses real tenants, and never invokes any approval/mutation method
with valid credentials.
"""
from pathlib import Path
import os
import stat
import time

import httpx
from jose import jwt

SOCKET = "/run/servgo-booking-mcp/mcp.sock"
HANDOFF = Path("/opt/ai_growth_os/deploy/booking_mcp.env")
URL = "http://127.0.0.1:8091"
BODY = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                   "clientInfo": {"name": "servgo-socket-smoke", "version": "1"}}}


def smoke():
    directory = Path(SOCKET).parent.lstat()
    endpoint = Path(SOCKET).lstat()
    assert stat.S_ISDIR(directory.st_mode) and directory.st_uid == 0 and stat.S_IMODE(directory.st_mode) == 0o700
    assert stat.S_ISSOCK(endpoint.st_mode) and endpoint.st_uid == 0 and stat.S_IMODE(endpoint.st_mode) == 0o600
    info = HANDOFF.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o600
    keys = dict(line.split("=", 1) for line in HANDOFF.read_text().splitlines())
    key = keys["BOOKING_MCP_SIGNING_KEY"]
    now = int(time.time())
    claims = {"iss": "servgo-trusted-host", "aud": "servgo-booking-mcp", "sub": "2147483647",
              "biz": 2147483647, "iat": now, "exp": now + 60}
    token = jwt.encode(claims, key, algorithm="HS256")
    wrong = jwt.encode(claims, keys["BOOKING_MCP_APPROVAL_KEY"], algorithm="HS256")
    with httpx.Client(transport=httpx.HTTPTransport(uds=SOCKET, trust_env=False),
                      timeout=5, trust_env=False, follow_redirects=False) as client:
        for _ in range(10):
            try:
                response = client.get(URL + "/mcp")
                if response.status_code == 401:
                    break
            except httpx.TransportError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("anonymous_mcp_not_rejected")
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token}
        assert client.post(URL + "/mcp", headers={**headers, "Authorization": "Bearer " + wrong}, json=BODY).status_code == 401
        assert client.post(URL + "/mcp", headers={**headers, "Origin": "https://example.invalid"}, json=BODY).status_code == 403
        assert client.post(URL + "/internal/booking-approval/confirm", headers=headers, json={}).status_code == 401
        response = client.post(URL + "/mcp", headers=headers, json=BODY)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "ServGo Booking"
    print("booking_mcp_socket_smoke=ok", flush=True)


if __name__ == "__main__":
    smoke()
