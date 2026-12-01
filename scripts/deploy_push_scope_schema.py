"""Run the reviewed additive migration using the existing pinned release connection."""
import os
from pathlib import Path
from scripts.deploy_business_creation_and_reminders import WEB_SERVICE, connect, run, wait_web_ready
from scripts.deploy_vk_id_guarded import remote_python

def main():
    mode = os.environ.get("PUSH_SCHEMA_MODE", "preflight")
    if mode not in {"preflight", "apply", "verify"}:
        raise RuntimeError("Unsupported migration mode")
    if mode == "apply" and os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise RuntimeError("Database writes require main")
    path = Path(__file__).resolve().parents[1] / "scripts/ops/servgo_push_scope_schema.py"
    source = path.read_text()
    compile(source, str(path), "exec")
    client = connect(os.environ["SERVGO_PASSWORD"])
    try:
        if run(client, "systemctl is-active " + WEB_SERVICE) != "active":
            raise RuntimeError("API must be active")
        wait_web_ready(client)
        result = remote_python(client, "\nimport sys\nsys.argv=['push_scope_schema', " + repr(mode) + "]\n" + source, 100)
        markers = {"preflight": ("PUSH_SCOPE_SCHEMA=MISSING", "PUSH_SCOPE_SCHEMA=READY"),
                   "verify": ("PUSH_SCOPE_SCHEMA=READY",),
                   "apply": ("PUSH_SCOPE_SCHEMA=READY", "PUSH_SCOPE_SCHEMA=APPLIED_VERIFIED")}
        if not any(marker in result.splitlines() for marker in markers[mode]):
            raise RuntimeError("Missing validated schema marker")
        print(result)
        wait_web_ready(client)
        print("PUSH_SCHEMA_API_HEALTH=200")
    finally:
        client.close()

if __name__ == "__main__":
    main()
