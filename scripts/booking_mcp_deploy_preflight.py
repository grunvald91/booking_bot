"""Read-only production topology check for the Booking MCP rollout.

No environment values, database queries, model requests, service restarts,
package installs or server file writes. Use the existing pinned SSH helper.
"""
import inspect
import json
import os
import shlex

from scripts.deploy_business_creation_and_reminders import connect, run


def remote_probe():
    import importlib.util
    import json
    import os
    from pathlib import Path
    import stat
    import subprocess

    def out(args):
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL).strip()

    def pid_of(service):
        value = out(["systemctl", "show", service, "-p", "MainPID", "--value"])
        if not value.isdecimal() or int(value) <= 1:
            raise RuntimeError("Booking API is not running")
        return int(value)

    def metadata(pid):
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
        ids = {line.split(":")[0]: line.split()[2] for line in lines if line.startswith(("Uid:", "Gid:"))}
        return {"uid": int(ids["Uid"]), "gid": int(ids["Gid"])}

    pid = pid_of("booking-web-api.service")
    entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    keys = {item.split(b"=", 1)[0] for item in entries if b"=" in item and item.split(b"=", 1)[1]}
    print(json.dumps({"booking_api": metadata(pid), "database_url_set": b"DATABASE_URL" in keys,
                      "studio_internal_key_set": b"STUDIO_INTERNAL_KEY" in keys,
                      "bot_token_set": b"BOT_TOKEN" in keys}), flush=True)

    def package_check(command):
        code = ("import importlib.metadata as m,json\n"
                "names=('mcp','PyJWT','uvicorn','httpx','fastapi','cryptography')\n"
                "versions={}\n"
                "for name in names:\n"
                " try: versions[name]=m.version(name)\n"
                " except m.PackageNotFoundError: versions[name]=None\n"
                "print(json.dumps(versions))")
        return json.loads(out(command + ["-B", "-c", code]))

    print(json.dumps({"booking_packages": package_check(["/opt/booking_bot/venv/bin/python"])}), flush=True)
    name = "ai-growth-os-api-1"
    if out(["docker", "inspect", "--format", "{{.State.Running}}", name]) != "true":
        raise RuntimeError("Growth API is not running")
    host_pid = int(out(["docker", "inspect", "--format", "{{.State.Pid}}", name]))
    print(json.dumps({"growth_host_identity": metadata(host_pid),
                      "growth_container_uid": int(out(["docker", "exec", name, "id", "-u"])),
                      "growth_container_gid": int(out(["docker", "exec", name, "id", "-g"])),
                      "growth_packages": package_check(["docker", "exec", name, "python"])}), flush=True)
    path = Path("/run/servgo-booking-mcp")
    try:
        info = path.lstat()
        directory = {"exists": True, "directory": stat.S_ISDIR(info.st_mode),
                     "uid": info.st_uid, "gid": info.st_gid, "mode": oct(stat.S_IMODE(info.st_mode))}
    except FileNotFoundError:
        directory = {"exists": False}
    socket = path / "mcp.sock"
    try:
        info = socket.lstat()
        socket_status = {"exists": True, "socket": stat.S_ISSOCK(info.st_mode),
                         "uid": info.st_uid, "gid": info.st_gid, "mode": oct(stat.S_IMODE(info.st_mode))}
    except FileNotFoundError:
        socket_status = {"exists": False}
    print(json.dumps({"socket_directory": directory, "socket": socket_status}), flush=True)
    print("booking_mcp_preflight=complete; production_untouched=yes", flush=True)


def main():
    password = os.environ.get("SERVGO_PASSWORD")
    if not password:
        raise RuntimeError("Missing existing GitHub SSH secret")
    source = inspect.getsource(remote_probe) + "\nremote_probe()\n"
    client = connect(password)
    try:
        # The existing helper suppresses remote stderr. Only fixed diagnostic
        # fields above are printed; never print systemctl Environment or docker inspect.
        print(run(client, "python3 -B -c " + shlex.quote(source), timeout=90))
    finally:
        client.close()


if __name__ == "__main__":
    main()
