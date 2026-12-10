"""Upload only the reviewed staging assets to an ephemeral root-only directory."""
import os
from pathlib import Path
import re
import shlex

from scripts.deploy_business_creation_and_reminders import connect, run
from scripts.stage_booking_mcp import SHARED, UNITS

ROOT = Path(__file__).resolve().parents[1]
ASSETS = SHARED + ("scripts/stage_booking_mcp.py", "scripts/booking_mcp_service.py",
                   "scripts/activate_booking_mcp_socket.py", "scripts/smoke_booking_mcp_socket.py") + tuple("deploy/systemd/" + x for x in UNITS)


def main():
    password = os.environ.get("SERVGO_PASSWORD", "")
    if not password:
        raise RuntimeError("Missing existing SSH secret")
    apply = os.environ.get("APPLY") == "true"
    with connect(password) as client:
        directory = run(client, "mktemp -d /opt/booking_bot/.mcp-stage.XXXXXXXX")
        if not re.fullmatch(r"/opt/booking_bot/\.mcp-stage\.[A-Za-z0-9]{8}", directory):
            raise RuntimeError("Unexpected staging path")
        try:
            with client.open_sftp() as sftp:
                for name in ASSETS:
                    path = directory + "/" + name
                    run(client, "install -d -m 0700 " + shlex.quote(str(Path(path).parent)))
                    with sftp.open(path, "wx") as out:
                        out.write((ROOT / name).read_bytes())
                    sftp.chmod(path, 0o600)
                    with sftp.open(path, "rb") as saved:
                        if saved.read() != (ROOT / name).read_bytes():
                            raise RuntimeError("Staging checksum mismatch")
            command = "python3 -B " + shlex.quote(directory + "/scripts/activate_booking_mcp_socket.py") + (" --apply" if apply else "")
            _, stdout, stderr = client.exec_command(command, timeout=1200)
            output = stdout.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()
            for line in output.splitlines():
                if re.fullmatch(r"(?:booking_mcp_[a-z_]+|growth_env_mode)=[a-zA-Z0-9_:;=]+", line):
                    print(line, flush=True)
            if code:
                raise RuntimeError("Private MCP staging failed; see stage marker")
        finally:
            run(client, "rm -rf -- " + shlex.quote(directory))


if __name__ == "__main__":
    main()
