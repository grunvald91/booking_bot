"""Anonymous, deliberately invalid requests. No credentials, audio, tenant or command."""
import json
import urllib.error
import urllib.request

ORIGIN = "https://servgo.ru"
CHECKS = (
    ("/api/health", False, {200}),
    ("/api/admin/schedule/voice/capability?business_id=0", False, {401, 403}),
    ("/api/admin/schedule/voice/dictate?business_id=0", True, {401, 403}),
    ("/api/admin/schedule/dispatch/messages?business_id=0", True, {401, 403}),
    ("/api/admin/schedule/dispatch/confirm?business_id=0", True, {401, 403}),
    ("/api/admin/schedule/dispatch/state?business_id=0", True, {401, 403}),
    ("/studio/voice/service/dictate", True, {401}),
    ("/studio/admin-schedule/service/messages", True, {401}),
    ("/studio/admin-schedule/service/confirm", True, {401}),
    ("/studio/admin-schedule/service/state", True, {401}),
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def audit():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    findings = 0
    for path, post, allowed in CHECKS:
        result = {"route": path.split("?")[0]}
        try:
            request = urllib.request.Request(
                ORIGIN + path, data=b"{}" if post else None,
                headers={"Content-Type": "application/json", "Accept": "application/json",
                         "Cache-Control": "no-store", "User-Agent": "ServGoVoiceReadOnlySmoke/1.0"})
            try:
                response = opener.open(request, timeout=8)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                result["http"] = response.status
                result["mime"] = response.headers.get_content_type()
                ok = response.status in allowed and result["mime"] == "application/json"
                if path == "/api/health":
                    ok = ok and json.loads(response.read(4096)).get("status") == "ok"
                result["status"] = "pass" if ok else "finding"
        except (OSError, ValueError, AttributeError) as error:
            result["status"] = "unreachable"
            result["error"] = type(error).__name__
        findings += result["status"] != "pass"
        print("VOICE LIVE:", json.dumps(result), flush=True)
    print("VOICE LIVE SUMMARY:", json.dumps({"checks": len(CHECKS), "findings": findings}), flush=True)
    # This is an observation of the previous live release, not candidate CI.
    return findings


if __name__ == "__main__":
    audit()
