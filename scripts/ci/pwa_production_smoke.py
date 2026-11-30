#!/usr/bin/env python3
"""Anonymous, bounded HTTPS smoke for the deployed canonical ServGo PWA.

No login attempts, session cookies, OAuth initiation, logout, writes, credentials,
or external redirect following. Never logs response bodies or redirect queries.
A failed check is a finding, not permission to change production.
"""
import argparse
import json
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ORIGIN = "https://servgo.ru"
LIMIT = 2_000_000
TIMEOUT = 8

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.manifests = []
        self.root = False
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "link" and "manifest" in (values.get("rel") or "").split():
            self.manifests.append(values.get("href"))
        if values.get("id") == "root":
            self.root = True

def get(path):
    if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
        raise ValueError("Only fixed local paths allowed")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        response = opener.open(Request(ORIGIN + path, headers={
            "User-Agent": "ServGoPWAReadOnlySmoke/1.0", "Accept": "*/*",
            "Cache-Control": "no-cache"}), timeout=TIMEOUT)
    except HTTPError as exc:
        response = exc
    except (URLError, OSError, TimeoutError) as exc:
        return {"error": type(exc).__name__}
    with response:
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            return {"error": "body-too-large"}
        return {"status": response.code, "mime": response.headers.get_content_type(),
                "cache": response.headers.get("Cache-Control", ""),
                "location": response.headers.get("Location", ""), "body": data}

def safe_target(path, location):
    if not location:
        return None
    target = urlsplit(urljoin(ORIGIN + path, location))
    if target.scheme != "https" or target.netloc != "servgo.ru":
        return "external"
    return target.path

def check(path, kind, r):
    if "error" in r:
        return "unreachable", r["error"]
    status, mime, body = r["status"], r["mime"], r["body"]
    target = safe_target(path, r["location"])
    if kind == "shell":
        h = Head()
        h.feed(body.decode("utf-8", "replace"))
        ok = status == 200 and mime == "text/html" and h.root and "/manifest.webmanifest" in h.manifests
    elif kind == "manifest":
        try:
            m = json.loads(body)
            ok = status == 200 and mime in {"application/manifest+json", "application/json"} and m["scope"] == "/" and m["start_url"] == "/" and m["display"] == "standalone"
        except (ValueError, KeyError, TypeError):
            ok = False
    elif kind == "worker":
        ok = status == 200 and mime in {"text/javascript", "application/javascript"} and b"addEventListener" in body and b"fetch" in body
    elif kind == "png":
        ok = status == 200 and mime == "image/png" and body.startswith(b"\x89PNG\r\n\x1a\n")
    elif kind == "svg":
        ok = status == 200 and mime == "image/svg+xml" and b"<svg" in body
    elif kind == "health":
        try:
            ok = status == 200 and mime == "application/json" and json.loads(body).get("status") == "ok"
        except (ValueError, AttributeError):
            ok = False
    elif kind == "studio-login":
        ok = status in {302, 303, 307, 308} and target == "/login"
    elif kind == "studio-protected":
        ok = status in {401, 403} or (status in {302, 303, 307, 308} and target in {"/studio/login", "/login"})
    elif kind == "mail-protected":
        # 404 is a disabled/unverified route, not a pass.
        ok = status in {401, 403} or (status in {302, 303, 307, 308} and target in {"/mail", "/login"})
    else:
        raise ValueError("Unknown check kind")
    return ("pass" if ok else "finding"), None

CHECKS = [
    ("/", "shell"), ("/login", "shell"), ("/admin", "shell"),
    ("/workspace/studio-entry", "shell"), ("/workspace/mail", "shell"),
    ("/manifest.webmanifest", "manifest"), ("/sw.js", "worker"),
    ("/icon-192.png", "png"), ("/icon-512.png", "png"),
    ("/icon-maskable-512.png", "png"), ("/apple-touch-icon.png", "png"),
    ("/favicon.svg", "svg"), ("/api/health", "health"),
    ("/studio/assets/servgo.svg", "svg"), ("/studio/login", "studio-login"),
    ("/studio", "studio-protected"), ("/studio/team", "studio-protected"),
    ("/api/owner-mail/workspace", "mail-protected"),
    ("/api/owner-mail/workspace/mailbox", "mail-protected"),
]

def audit(fetch=get):
    rows = []
    for path, kind in CHECKS:
        try:
            r = fetch(path)
            state, reason = check(path, kind, r)
        except (OSError, ValueError, TimeoutError) as exc:
            r, state, reason = {}, "unreachable", type(exc).__name__
        rows.append({"path": path, "kind": kind, "result": state, "reason": reason,
                     "status": r.get("status"), "mime": r.get("mime"),
                     "redirect_path": safe_target(path, r.get("location", ""))})
    return rows

def self_test():
    def response(status=200, mime="text/html", body=b"", location=""):
        return {"status": status, "mime": mime, "body": body, "location": location}
    shell = response(body=b'<link rel="manifest" href="/manifest.webmanifest"><div id="root"></div>')
    assert check("/", "shell", shell)[0] == "pass"
    assert check("/studio", "studio-protected", shell)[0] == "finding"
    assert check("/studio/login", "studio-login", response(303, location="/login?next=abc"))[0] == "pass"
    assert check("/studio/login", "studio-login", response(303, location="https://growth.servgo.ru/login"))[0] == "finding"
    assert check("/api/owner-mail/workspace", "mail-protected", response(404))[0] == "finding"
    assert check("/sw.js", "worker", shell)[0] == "finding"
    assert check("/api/health", "health", response(200, "application/json", b'{"status":"ok"}'))[0] == "pass"
    assert safe_target("/studio", "//example.com/x?secret=1") == "external"
    assert safe_target("/studio", "/login?token=secret") == "/login"
    assert len(audit(lambda _: {"error": "timeout"})) == len(CHECKS)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    self_test()
    if args.self_test:
        print("Production smoke self-test passed")
        return
    rows = audit()
    for row in rows:
        print("PWA LIVE:", json.dumps(row, ensure_ascii=False))
    counts = {s: sum(r["result"] == s for r in rows) for s in ("pass", "finding", "unreachable")}
    print("PWA LIVE SUMMARY:", json.dumps(counts))
    # Keep the read-only audit separate from code CI. A finding is explicitly
    # non-green, even if it is an existing production condition.
    raise SystemExit(0 if counts["pass"] == len(rows) else 1)

if __name__ == "__main__":
    main()
