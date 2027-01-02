"""Materialize only the voice changes on disposable copies of the migration sources.
Never run against an installed service. No SSH, network, credentials or SQL writes.
"""
from pathlib import Path
import ast
import hashlib
import json
import shutil
import subprocess
import sys

GROWTH = "9970b05fd421105b326859d645c32ce934c519e1"
BOOKING = "8b3b3063e6e59ed0f6248b35ec323dcf80046289"
MEDIA = "b2348e7468a68e75adf22fc5edd00602fa4cf06d"
FOUNDATION = "78f462125b0db8e94768c4d45f57151d754dc8b5"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def pinned(root, commit):
    require(git(root, "rev-parse", "HEAD").decode().strip() == commit, "wrong source")
    require(not git(root, "status", "--porcelain", "--untracked-files=no"), "modified inputs")


def once(text, before, after):
    require(text.count(before) == 1, "candidate baseline changed")
    return text.replace(before, after, 1)


def materialize(root):
    base, src, media, foundation = [root / name for name in ("growth", "booking", "media", "fix")]
    for folder, revision in [(base, GROWTH), (src, BOOKING), (media, MEDIA), (foundation, FOUNDATION)]:
        pinned(folder, revision)
    dest = root / "candidate"
    require(not dest.exists(), "fresh directory required")
    # Growth API keeps the two migration fixes. Do not copy draft workflows.
    dest.mkdir()
    for folder in ("app", "alembic"):
        shutil.copytree(base / folder, dest / folder)
    for path, sha in {
        "alembic/versions/0001_initial_foundation.py": "8b83abdb7221af36c16ac0d1f7caf24a4ac6be15",
        "app/db/migration_foundation_0001.py": "73fb2bd8346879b5a3d4a7e0d9498a2f0aa07529",
    }.items():
        require(git(foundation, "rev-parse", "HEAD:" + path).decode().strip() == sha, "foundation drift")
        shutil.copyfile(foundation / path, dest / path)
    module = "services/booking_bot"
    out = dest / module
    shutil.copytree(base / module, out, ignore=lambda p, _: {"frontend", "booking_ui_sdk"} if Path(p) == base / module / "web" else set())
    server = module + "/webapp/server.py"
    require(git(media, "rev-parse", "HEAD:" + server).decode().strip() == "f8cb059baf654de8b5f4215569403cae0baffac7", "media baseline drift")
    shutil.copyfile(media / server, dest / server)
    # API-only scope. The independent bot, promo, shared volumes and schema are untouched.
    for path in ("web/api/booking_contract.py", "web/api/routes/studio_schedule.py",
                 "web/api/routes/admin.py", "web/api/routes/crm.py", "database/booking_safety.py"):
        shutil.copyfile(src / path, out / path)
    # Restore the matching same-origin Mail UI and central-session checks.
    # Live enablement is a separate decision. Do not write any environment.
    for filename in ("owner_mail.py", "mail_pwa.py", "mail_campaign_dashboard.html", "owner_mail_ui.html"):
        path = "web/api/routes/" + filename
        shutil.copyfile(src / path, out / path)
    # Bring in the existing receipt mapping only, with no other model differences.
    models = out / "database/models.py"
    donor = (src / "database/models.py").read_text()
    node, = [x for x in ast.parse(donor).body if isinstance(x, ast.ClassDef) and x.name == "StudioBookingRequest"]
    require("class StudioBookingRequest(" not in models.read_text(), "duplicate receipt")
    models.write_text(models.read_text() + "\n\n" + ast.get_source_segment(donor, node) + "\n")
    # No legacy audio endpoint on this target. Only capability and text dispatch.
    route = "web/api/routes/admin_voice.py"
    code = (src / route).read_text()
    code = ('"""Schedule capability and authenticated text dispatch."""\n' +
            code[code.index("from datetime import date"):code.index("VOICE_URL =")] +
            "MAX_DURATION_MS = 60_000\n\n\n" +
            code[code.index("async def _scope("):code.index("async def _recognize(")] +
            code[code.index("# The same dispatcher"):])
    code = once(code, "Depends, File, Form, HTTPException, Response, UploadFile", "Depends, HTTPException, Response")
    # Local recognition needs the existing dispatcher connection only.
    code = once(code, 'return os.getenv("VOICE_API_KEY", "")', 'return os.getenv("STUDIO_INTERNAL_KEY", "")')
    require("/dictate" not in code and "UploadFile" not in code, "audio route present")
    (out / route).write_text(code)
    main = out / "web/api/main.py"
    anchor = 'app.include_router(studio_schedule.router, tags=["studio"])'
    main.write_text(once(main.read_text(), anchor, anchor + "\nfrom .routes import admin_voice\napp.include_router(admin_voice.router)"))
    for filename in ("test_studio_schedule.py", "test_crm_api.py", "test_booking_safety.py",
                     "test_admin_booking_notifications.py", "test_mail_same_origin.py", "test_studio_identity.py", "test_studio_schedule_workdates.py"):
        shutil.copyfile(src / "tests" / filename, out / "tests" / filename)
    # Only a test copy. Install no new dependencies in the runtime.
    for path in ("requirements.txt", "web/api/requirements.txt", "web/frontend/package-lock.json"):
        require((src/path).read_bytes() == (base/module/path).read_bytes(), "dependency drift")
    for path in ("web/frontend", "web/booking_ui_sdk"):
        shutil.copytree(src/path, out/path)
    for path in ("onboarding.html", "js/altcha-intake-1.5.1.js", "js/altcha-license.txt"):
        target = out / "webapp/static" / path
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src / "webapp/static" / path, target)
    require((out / "web/frontend/src/voice/tinyasr-client.js").read_bytes() ==
            (dest / "app/api/assets/tinyasr-client.js").read_bytes(), "SDK mismatch")
    changed = {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(out.rglob("*.py")) if str(p.relative_to(out)).startswith(("web/api/", "database/"))
               and (not (base / module / p.relative_to(out)).exists() or
                    (base / module / p.relative_to(out)).read_bytes() != p.read_bytes())}
    require(len(changed)==10, "unexpected API scope")
    print(json.dumps({"booking_api": changed, "deployed": False}, sort_keys=True))


if __name__ == "__main__":
    materialize(Path(sys.argv[1]).resolve())
