"""Guarded release of Booking MCP backend via the existing pinned SSH channel.

Default is read-only. Apply only from main, after CI and Growth preparation.
No MCP activation or frontend upload. No database changes.
"""
from pathlib import Path
import ast
import os
import shlex
import stat
import subprocess
import time

from scripts.deploy_business_creation_and_reminders import ROOT, WEB_SERVICE, connect, put, run, wait_web_ready
from scripts.servgo_unified_api_release import classify, read, sha
from scripts.stage_booking_mcp import reviewed_source_equal

BASE_SHA = "f6fc1f2c0f8807e83d53ecc75a32e14905dc3178"
FILES = (
    "web/api/booking_contract.py", "web/api/booking_mcp.py",
    "web/api/booking_mcp_preview.py", "web/api/requirements-booking-mcp.txt",
    "web/api/routes/studio_schedule.py", "web/api/routes/admin_voice.py",
)
NEW = frozenset(FILES[:4])
# Dependencies used by the private process must match reviewed checkout too.
UNCHANGED = ("web/api/routes/admin.py", "web/api/routes/studio_sso.py",
             "database/models.py", "requirements.txt", "web/api/requirements.txt")


def plan(current, baseline, desired):
    actions = {p: classify(current[p], baseline[p], desired[p]) for p in FILES}
    actions.update({p: "already" if current[p] == desired[p] else
                    "equivalent" if reviewed_source_equal(p, current[p], desired[p]) else "conflict"
                    for p in UNCHANGED})
    return actions


def sso_drift_summary(current: bytes, desired: bytes) -> dict:
    """Compare syntax without sending production source or literals to logs."""
    def parts(source):
        tree = ast.parse(source)
        definitions = {}
        context = []
        order = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                definitions.setdefault(node.name, []).append(ast.dump(node, include_attributes=False))
                order.append(("definition", node.name))
            else:
                order.append(("context", len(context)))
                context.append(ast.dump(node, include_attributes=False))
        return definitions, context, order
    old, old_context, old_order = parts(current)
    new, new_context, new_order = parts(desired)
    return {
        "module_context_equal": old_context == new_context,
        "ordered_ast_without_type_comments_equal": ast.dump(ast.parse(current), include_attributes=False) == ast.dump(ast.parse(desired), include_attributes=False),
        "live_order": [value if kind == "definition" and value in new else "<unrecognized>" if kind == "definition" else f"context:{value}" for kind, value in old_order],
        "reviewed_order": [value if kind == "definition" else f"context:{value}" for kind, value in new_order],
        "complete_ordered_ast_equal": reviewed_source_equal("web/api/routes/studio_sso.py", current, desired),
        "changed_known_definitions": sorted(name for name in new if name in old and new[name] != old[name]),
        "missing_known_definitions": sorted(name for name in new if name not in old),
        "extra_definition_count": len(set(old) - set(new)),
    }


def diagnose_sso(checkout, current, desired):
    import json
    if current is None:
        print("studio_sso_missing=true", flush=True)
        return
    path = "web/api/routes/studio_sso.py"
    refs = subprocess.check_output(["git", "log", "--all", "--format=%H", "-n", "200", "--", path],
                                   cwd=checkout, text=True).splitlines()
    matches = []
    for ref in refs:
        result = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=checkout, capture_output=True)
        if result.returncode == 0 and result.stdout == current:
            matches.append(ref)
    print("studio_sso_history_matches=" + json.dumps(matches), flush=True)
    print("studio_sso_live_sha256=" + sha(current), flush=True)
    try:
        summary = sso_drift_summary(current, desired)
    except (SyntaxError, ValueError):
        print("studio_sso_ast_invalid=true", flush=True)
    else:
        print("studio_sso_ast_summary=" + json.dumps(summary, sort_keys=True), flush=True)


def safe_read(sftp, target):
    try:
        info = sftp.lstat(target)
    except FileNotFoundError:
        return None, 0o644
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
        raise RuntimeError("Unexpected backend file type or owner")
    return read(sftp, target), stat.S_IMODE(info.st_mode)


def verify_growth_receipt(client):
    code = run(client, "curl -sS -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8091/studio/admin-schedule/service/receipt -X POST -H 'Content-Type: application/json' -d '{}'")
    if code != "401":
        raise RuntimeError("Growth receipt route is not ready or not protected")


def verify_booking_routes(client):
    # No real business/customer/booking ID or authenticated writes.
    # A 422 is input validation, not evidence that authentication is enforced.
    for path in ("/admin/schedule/dispatch/messages", "/admin/schedule/dispatch/confirm",
                 "/admin/schedule/dispatch/receipt", "/admin/schedule/dispatch/state",
                 "/admin/schedule/dispatch/contact"):
        status = run(client, "curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -X POST -H 'Content-Type: application/json' -d '{}' " +
                     shlex.quote("http://127.0.0.1:8000" + path + "?business_id=0"))
        if status not in ("401", "403"):
            raise RuntimeError("Unexpected anonymous relay response: " + path)


def main():
    checkout = Path(__file__).resolve().parents[1]
    apply = os.environ.get("APPLY", "false") == "true"
    if apply and os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Apply requires the reviewed main branch")
    password = os.environ.get("SERVGO_PASSWORD", "")
    if not password:
        raise RuntimeError("Missing existing GitHub SSH secret")
    desired = {p: (checkout / p).read_bytes() for p in FILES + UNCHANGED}
    baseline = {}
    for p in FILES:
        if p in NEW:
            baseline[p] = None
        else:
            baseline[p] = subprocess.check_output(["git", "show", f"{BASE_SHA}:{p}"], cwd=checkout)
        if p.endswith(".py"):
            compile(desired[p], p, "exec")
    with connect(password) as client, client.open_sftp() as sftp:
        if run(client, "systemctl is-active " + WEB_SERVICE) != "active":
            raise RuntimeError("Booking API inactive")
        wait_web_ready(client)
        old = {}
        modes = {}
        for p in FILES + UNCHANGED:
            old[p], modes[p] = safe_read(sftp, ROOT + "/" + p)
        actions = plan(old, baseline, desired)
        for p, action in actions.items():
            print(f"backend_file={p} action={action} current_sha256={sha(old[p])[:16]} intended_sha256={sha(desired[p])[:16]}", flush=True)
        if actions["web/api/routes/studio_sso.py"] == "conflict":
            diagnose_sso(checkout, old["web/api/routes/studio_sso.py"], desired["web/api/routes/studio_sso.py"])
        if "conflict" in actions.values():
            raise RuntimeError("Backend drift: reviewed baseline or explicit reconciliation required")
        todo = [p for p in FILES if actions[p] != "already"]
        print("booking_mcp_backend_preflight=ok changes=" + str(len(todo)), flush=True)
        if not apply:
            return
        verify_growth_receipt(client)
        if not todo:
            verify_booking_routes(client)
            print("booking_mcp_backend_release=already_ready flags_unchanged=yes", flush=True)
            return
        backup = ROOT + "/.booking-mcp-api-backups/" + str(time.time_ns())
        run(client, "install -d -m 0700 " + shlex.quote(backup))
        changed = []
        try:
            for i, p in enumerate(FILES):
                if p not in todo:
                    continue
                target = ROOT + "/" + p
                if safe_read(sftp, target)[0] != old[p]:
                    raise RuntimeError("Backend changed after preflight")
                if old[p] is not None:
                    run(client, "cp -p -- " + shlex.quote(target) + " " + shlex.quote(backup + "/" + str(i)))
                changed.append(p)
                put(sftp, target, desired[p], modes[p])
                if safe_read(sftp, target)[0] != desired[p]:
                    raise RuntimeError("Upload verification failed")
            run(client, "cd " + shlex.quote(ROOT) + " && ./venv/bin/python -m py_compile " +
                " ".join(shlex.quote(p) for p in FILES if p.endswith(".py")))
            run(client, "systemctl restart " + WEB_SERVICE, timeout=70)
            wait_web_ready(client)
            verify_booking_routes(client)
            print("booking_mcp_backend_release=ok flags_unchanged=yes", flush=True)
        except Exception:
            for p in reversed(changed):
                target = ROOT + "/" + p
                if old[p] is None:
                    run(client, "rm -f -- " + shlex.quote(target))
                else:
                    run(client, "cp -p -- " + shlex.quote(backup + "/" + str(FILES.index(p))) + " " + shlex.quote(target))
            if changed:
                run(client, "systemctl restart " + WEB_SERVICE, timeout=70)
                wait_web_ready(client)
            print("booking_mcp_backend_rollback=ok", flush=True)
            raise


if __name__ == "__main__":
    main()
