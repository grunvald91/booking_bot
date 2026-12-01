"""Guarded release of the already-reviewed PWA backend changes."""
import ast
import hashlib
import os
from pathlib import Path
import shlex
import time
from scripts.deploy_business_creation_and_reminders import (
    ROOT, WEB_SERVICE, BOT_SERVICE, connect, put, run, wait_web_ready,
)
from scripts.deploy_push_scope_schema import main as verify_schema

BASELINES = {
    "database/database.py": "bd95299ddf2be7b0a00dfbac47c3445fce5401d5",
    "web/api/routes/notifications.py": "70cddc435a7bdbe1b55c886e02cf5c82f2422d44",
    "web/api/routes/mail_pwa.py": "b8ab5e91978bd906d28cd006e7926c15e9f9b45a",
}
MODEL = "database/models.py"
FILES = (MODEL, *BASELINES)
REQUIRED = ("bot/services/push_binding.py", "bot/services/webpush.py", "bot/services/push_routes.py")

def blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()

def canonical(data):
    return ast.dump(ast.parse(data), include_attributes=False)

def model_baseline(current, desired):
    """Only allow adding the exact single reviewed ORM field, no other AST drift."""
    try:
        tree = ast.parse(desired)
        classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PushSubscription"]
        if len(classes) != 1:
            return False
        cls = classes[0]
        fields = [n for n in cls.body if isinstance(n, ast.AnnAssign)
                  and isinstance(n.target, ast.Name) and n.target.id == "binding_scope"]
        expected = ast.parse("binding_scope: Mapped[str] = mapped_column(String(64), nullable=False, default='legacy', server_default='legacy')").body[0]
        if len(fields) != 1 or ast.dump(fields[0]) != ast.dump(expected):
            return False
        cls.body.remove(fields[0])
        return canonical(current) == ast.dump(tree, include_attributes=False)
    except (SyntaxError, UnicodeError, ValueError):
        return False

def classify(path, current, desired):
    if current == desired:
        return "already"
    if path == MODEL:
        if canonical(current) == canonical(desired):
            return "equivalent"
        if model_baseline(current, desired):
            return "update"
    elif blob(current) == BASELINES[path]:
        return "update"
    raise RuntimeError("Unreviewed production drift: " + path)

def verify_api(client):
    wait_web_ready(client)
    code = run(client, "curl -sS --max-time 10 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8000/notifications/subscription-status")
    if code != "422":
        raise RuntimeError("Push status route failed")
    code = run(client, "curl -sS --max-time 10 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:8000/notifications/revoke")
    if code != "422":
        raise RuntimeError("Push revoke route failed")
    print("PWA_BACKEND_ROUTES=verified", flush=True)

def main():
    apply = os.getenv("APPLY") == "true"
    if apply and os.getenv("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Apply requires main")
    os.environ["PUSH_SCHEMA_MODE"] = "verify"
    verify_schema()
    desired = {p: Path(p).read_bytes() for p in FILES+REQUIRED}
    client = connect(os.environ["SERVGO_PASSWORD"])
    sftp = client.open_sftp()
    original, modes, todo, changed = {}, {}, [], []
    backup = ROOT + "/.pwa-backend-backups/" + str(time.time_ns())
    q = shlex.quote
    try:
        for unit in (WEB_SERVICE, BOT_SERVICE):
            if run(client, "systemctl is-active "+unit) != "active":
                raise RuntimeError("Service inactive")
        for path in FILES+REQUIRED:
            target = ROOT+"/"+path
            with sftp.open(target,"rb") as f:
                current=f.read()
            if path in REQUIRED:
                if current != desired[path]:
                    raise RuntimeError("Missing reviewed push sender: "+path)
                continue
            compile(desired[path], path, "exec")
            state=classify(path,current,desired[path])
            print("PWA_BACKEND_FILE",path,state,flush=True)
            if state=="update":
                original[path]=current
                modes[path]=sftp.stat(target).st_mode & 0o777
                todo.append(path)
        print("PWA_BACKEND_PREFLIGHT=ok",flush=True)
        if not apply:
            return
        if todo:
            run(client,"install -d -m 0700 "+q(backup))
            for path in todo:
                target=ROOT+"/"+path
                with sftp.open(target,"rb") as f:
                    if f.read()!=original[path]:
                        raise RuntimeError("Source changed during release: "+path)
                run(client,"install -d -m 0700 "+q(str(Path(backup+"/"+path).parent))+" && cp -p "+q(target)+" "+q(backup+"/"+path))
                changed.append(path)
                put(sftp,target,desired[path],modes[path])
                with sftp.open(target,"rb") as f:
                    if f.read()!=desired[path]:
                        raise RuntimeError("Source verification failed: "+path)
            run(client,"cd "+q(ROOT)+" && ./venv/bin/python -m py_compile "+" ".join(map(q,FILES)),60)
            run(client,"systemctl restart "+WEB_SERVICE+" "+BOT_SERVICE,90)
        verify_api(client)
        if run(client,"systemctl is-active "+BOT_SERVICE)!="active":
            raise RuntimeError("Bot inactive")
        print("PWA_BACKEND_RELEASE=ok",flush=True)
    except BaseException:
        if changed:
            for path in reversed(changed):
                run(client,"cp -p "+q(backup+"/"+path)+" "+q(ROOT+"/"+path))
            run(client,"systemctl restart "+WEB_SERVICE+" "+BOT_SERVICE,90)
            wait_web_ready(client)
            print("PWA_BACKEND_ROLLBACK=ok",flush=True)
        raise
    finally:
        sftp.close()
        client.close()
if __name__ == "__main__":
    main()
