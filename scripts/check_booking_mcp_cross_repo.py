"""Run the actual Growth dispatcher against a disposable BookingBot MCP server.

Requires two local checkouts, their separately installed dependencies and
an unused loopback port 8091 or a disposable Unix socket. Never point this runner at production.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"tests"))
# Force test configuration before application modules are imported.
os.environ["BOT_TOKEN"]="test-token"
os.environ["DATABASE_URL"]="sqlite+aiosqlite:///:memory:"

from cryptography.fernet import Fernet
from sqlalchemy import func,select
import uvicorn
from database.models import User, Service, Booking, StudioBookingRequest
from test_studio_schedule import StudioScheduleTest


async def run(growth_root, growth_python, socket_path=None):
    # Bind ourselves before the fixture starts. An existing service must
    # never accidentally receive the test client's signed approval.
    with socket.socket(socket.AF_UNIX if socket_path else socket.AF_INET) as sock:
        sock.bind(socket_path if socket_path else ("127.0.0.1",8091))
        fixture=StudioScheduleTest("test_mcp_real_prepare_approval_and_replay")
        await fixture.asyncSetUp()
        try:
            async with fixture.sessions() as db:
                client=await db.scalar(select(User).where(User.telegram_id==3))
                svc=await db.scalar(select(Service).where(Service.business_id==fixture.business_id))
                descriptor={"user_id":fixture.owner_id,"business_id":fixture.business_id,
                    "socket_path":socket_path,
                    "selection":{"contact_key":f"u:{client.id}","service_id":svc.id,
                                 "resource_id":fixture.master_id,"day":fixture.day.isoformat(),"time":"11:00"}}
            with mock.patch.dict(os.environ,{"BOOKING_MCP_SIGNING_KEY":"fixture-read-"+"r"*40,
                    "BOOKING_MCP_APPROVAL_KEY":"fixture-approval-"+"a"*40,
                    "BOOKING_MCP_PREVIEW_KEY":Fernet.generate_key().decode()}):
                from web.api import booking_mcp
                with mock.patch.object(booking_mcp,"async_session",fixture.sessions), \
                     mock.patch("web.api.routes.admin.notify_manual_visit",new_callable=mock.AsyncMock) as notify:
                    server=uvicorn.Server(uvicorn.Config(booking_mcp.create_app(),log_level="warning",
                                                         lifespan="on",access_log=False))
                    task=asyncio.create_task(server.serve(sockets=[sock]))
                    process=None
                    try:
                        async with asyncio.timeout(10):
                            while not server.started:
                                if task.done():
                                    await task
                                    raise RuntimeError("Fixture server did not start")
                                await asyncio.sleep(.02)
                        env={"PATH":os.environ.get("PATH",""),"HOME":os.environ.get("HOME",""),
                             "LANG":"C.UTF-8","PYTHONUTF8":"1","SERVGO_BOOKING_DISPOSABLE_FIXTURE":"1"}
                        process=await asyncio.create_subprocess_exec(str(growth_python),
                            str(growth_root/"scripts/check_booking_mcp_cross_repo.py"),json.dumps(descriptor),
                            cwd=growth_root,env=env)
                        status=await asyncio.wait_for(process.wait(),timeout=120)
                        if status:
                            raise RuntimeError(f"Growth fixture exited with {status}")
                        async with fixture.sessions() as db:
                            assert await db.scalar(select(func.count()).select_from(StudioBookingRequest))==1
                            assert await db.scalar(select(func.count()).select_from(Booking))==5
                        assert notify.await_count==1
                        print("BOOKING_MCP_CROSS_REPO_ONE_WRITE_ONE_RECEIPT_OK",flush=True)
                    finally:
                        if process is not None and process.returncode is None:
                            process.kill()
                            await process.wait()
                        server.should_exit=True
                        await asyncio.wait_for(task,timeout=10)
        finally:
            await fixture.asyncTearDown()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--growth-root",required=True,type=Path)
    parser.add_argument("--growth-python",required=True,type=Path)
    parser.add_argument("--unix-socket",action="store_true")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="servgo-mcp-") as directory:
        socket_path=str(Path(directory)/"mcp.sock") if args.unix_socket else None
        asyncio.run(run(args.growth_root.resolve(),args.growth_python.absolute(),socket_path))
