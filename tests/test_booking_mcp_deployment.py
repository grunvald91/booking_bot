import base64
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest
from cryptography.fernet import Fernet
from scripts.booking_mcp_service import launch_env, select_live_env
from scripts.stage_booking_mcp import install_new

ROOT = Path(__file__).resolve().parents[1]


def test_service_env_only_inherits_required_shared_config():
    raw = b"DATABASE_URL=sqlite+aiosqlite:///:memory:\0STUDIO_INTERNAL_KEY=internal\0BOT_TOKEN=test\0UNRELATED_SECRET=private\0"
    current = {"BOOKING_MCP_SIGNING_KEY": "a" * 64, "BOOKING_MCP_APPROVAL_KEY": "b" * 64,
               "BOOKING_MCP_PREVIEW_KEY": Fernet.generate_key().decode(), "UNRELATED_SECRET": "not inherited"}
    env = launch_env(raw, current)
    assert env["DATABASE_URL"].startswith("sqlite") and "UNRELATED_SECRET" not in env
    assert env["BOOKING_MCP_SIGNING_KEY"] == "a" * 64
    with pytest.raises(RuntimeError):
        select_live_env(b"BOT_TOKEN=x\0")
    with pytest.raises(RuntimeError):
        launch_env(raw, {**current, "BOOKING_MCP_APPROVAL_KEY": "a" * 64})


def test_stage_does_not_replace_existing_files(tmp_path):
    p = tmp_path / "secret"
    install_new(p, b"original", 0o600)
    assert p.stat().st_mode & 0o777 == 0o600
    install_new(p, b"original", 0o600)
    with pytest.raises(RuntimeError):
        install_new(p, b"replacement", 0o600)
    assert p.read_bytes() == b"original"


def test_uvicorn_accepts_systemd_style_unix_listener(tmp_path):
    path = str(tmp_path / "mcp.sock")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(path)
        os.chmod(path, 0o600)
        listener.listen()
        fd = listener.fileno()
        env = {**os.environ, "DATABASE_URL": "sqlite+aiosqlite:///:memory:", "BOT_TOKEN": "test-token",
               "BOOKING_MCP_SIGNING_KEY": "a" * 64, "BOOKING_MCP_APPROVAL_KEY": "b" * 64,
               "BOOKING_MCP_PREVIEW_KEY": Fernet.generate_key().decode()}
        process = subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "web.api.booking_mcp:app",
                                    "--fd", str(fd), "--no-access-log"], cwd=ROOT, env=env,
                                   pass_fds=(fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=path), timeout=1) as client:
                for _ in range(100):
                    assert process.poll() is None
                    try:
                        response = client.get("http://127.0.0.1:8091/mcp")
                        assert response.status_code == 401
                        break
                    except httpx.TransportError:
                        time.sleep(0.1)
                else:
                    pytest.fail("MCP socket did not become ready")
            assert Path(path).stat().st_mode & 0o777 == 0o600
        finally:
            process.terminate()
            process.wait(timeout=10)
