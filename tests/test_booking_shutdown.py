"""Shutdown regression tests: real APScheduler, fake external transports."""
import asyncio
import os
import signal
import subprocess
import sys
import textwrap
from unittest.mock import AsyncMock, Mock

import pytest

from bot.services import scheduler as scheduling
from bot.services import cancellation_notification_worker as worker


@pytest.mark.asyncio
async def test_scheduler_drains_inflight_and_does_not_start_new_work(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    done = asyncio.Event()
    calls = []

    async def work(*, should_stop):
        calls.append("started")
        entered.set()
        await release.wait()
        assert should_stop()
        calls.append("finished")
        done.set()

    monkeypatch.setattr(scheduling, "run_cancellation_notifications", work)
    sched = scheduling.ReminderScheduler(Mock())
    sched.start()
    await asyncio.wait_for(entered.wait(), 2)
    shutdown = asyncio.create_task(sched.shutdown())
    await asyncio.sleep(0)
    assert sched._stopping.is_set()
    blocked = AsyncMock()
    await sched._run_tracked(blocked)
    blocked.assert_not_awaited()
    assert not shutdown.done()
    release.set()
    await asyncio.wait_for(shutdown, 2)
    assert done.is_set()
    assert calls == ["started", "finished"]
    assert not sched.scheduler.running
    assert not sched._active
    await sched.shutdown()  # idempotent


@pytest.mark.asyncio
async def test_timeout_cancels_stuck_job_and_awaits_finally(monkeypatch):
    entered = asyncio.Event()
    cleaned = asyncio.Event()

    async def work(*, should_stop):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            # Simulates async connection/session cleanup after cancellation.
            await asyncio.sleep(0)
            cleaned.set()

    monkeypatch.setattr(scheduling, "DRAIN_TIMEOUT", 0.02)
    monkeypatch.setattr(scheduling, "CANCEL_TIMEOUT", 0.5)
    monkeypatch.setattr(scheduling, "run_cancellation_notifications", work)
    sched = scheduling.ReminderScheduler(Mock())
    sched.start()
    await asyncio.wait_for(entered.wait(), 2)
    await asyncio.wait_for(sched.shutdown(), 2)
    assert cleaned.is_set()
    assert not sched._active


@pytest.mark.asyncio
async def test_stop_gate_does_not_claim_or_send_after_stop(monkeypatch):
    stop = asyncio.Event()
    stop.set()
    claim = AsyncMock()
    deliver = AsyncMock()
    monkeypatch.setattr(worker, "claim", claim)
    monkeypatch.setattr(worker, "deliver", deliver)
    await worker.drain(None, should_stop=stop.is_set)
    claim.assert_not_awaited()
    deliver.assert_not_awaited()


@pytest.mark.asyncio
async def test_claim_racing_shutdown_never_calls_provider(monkeypatch):
    stop = asyncio.Event()

    async def claim(*args):
        stop.set()
        return (1, "lease")
    deliver = AsyncMock()
    monkeypatch.setattr(worker, "claim", claim)
    monkeypatch.setattr(worker, "deliver", deliver)
    await worker.drain(None, should_stop=stop.is_set)
    deliver.assert_not_awaited()


@pytest.mark.asyncio
async def test_inflight_delivery_finishes_without_claiming_another(monkeypatch):
    stop = asyncio.Event()

    async def deliver(*args, **kwargs):
        stop.set()
        await asyncio.sleep(0)
    claim = AsyncMock(return_value=(1, "lease"))
    transport = AsyncMock(side_effect=deliver)
    monkeypatch.setattr(worker, "claim", claim)
    monkeypatch.setattr(worker, "deliver", transport)
    await worker.drain(None, should_stop=stop.is_set)
    claim.assert_awaited_once()
    transport.assert_awaited_once()


@pytest.mark.asyncio
async def test_next_scheduler_instance_recovers(monkeypatch):
    call = AsyncMock()
    monkeypatch.setattr(scheduling, "run_cancellation_notifications", call)
    for count in (1, 2):
        sched = scheduling.ReminderScheduler(Mock())
        sched.start()
        for _ in range(100):
            if call.await_count == count:
                break
            await asyncio.sleep(.01)
        assert call.await_count == count
        await sched.shutdown()


@pytest.mark.asyncio
async def test_entrypoint_drains_before_session_and_database_close(monkeypatch):
    from bot import main as entry
    events = []
    async def record(name):
        events.append(name)

    dispatcher = Mock()
    dispatcher.update.outer_middleware.return_value = lambda func: func
    dispatcher.start_polling = AsyncMock(side_effect=lambda *a, **kw: None)
    # AsyncMock awaits coroutine functions but not a lambda returning a coroutine.
    async def poll(*args, **kwargs):
        assert kwargs["close_bot_session"] is False
        events.append("polling stopped")
    dispatcher.start_polling.side_effect = poll
    bot = Mock()
    async def close_bot():
        await record("telegram")
    bot.session.close = close_bot
    async def close_runner():
        await record("webapp")
    runner = Mock()
    runner.cleanup = close_runner
    scheduler = Mock()
    async def close_scheduler():
        await record("scheduler")
    scheduler.shutdown = close_scheduler
    async def dispose():
        await record("database")
    monkeypatch.setattr(entry, "create_bot", lambda *a: bot)
    monkeypatch.setattr(entry, "_build_storage", AsyncMock(return_value=Mock()))
    monkeypatch.setattr(entry, "Dispatcher", Mock(return_value=dispatcher))
    monkeypatch.setattr(entry, "init_db", AsyncMock())
    monkeypatch.setattr(entry, "ReminderScheduler", Mock(return_value=scheduler))
    monkeypatch.setattr(entry, "run_webapp_server", AsyncMock(return_value=runner))
    monkeypatch.setattr(entry, "engine", Mock(dispose=dispose))
    await entry.main()
    assert events == ["polling stopped", "scheduler", "webapp", "telegram", "database"]


@pytest.mark.skipif(not os.environ.get("SERVGO_CANCEL_TEST_DATABASE_URL"), reason="requires PostgreSQL")
def test_sigterm_with_open_postgres_session_exits_cleanly():
    # Separate process and real SIGTERM; no external Telegram or business writes.
    source = textwrap.dedent("""
        import asyncio, os, signal
        from unittest.mock import Mock
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from bot.services import scheduler as scheduling
        async def main():
            stop = asyncio.Event()
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
            engine = create_async_engine(os.environ["SERVGO_CANCEL_TEST_DATABASE_URL"])
            sessions = async_sessionmaker(engine)
            async def work(*, should_stop):
                async with sessions() as db:
                    await db.execute(text("SELECT 1"))
                    print("SESSION_OPEN", flush=True)
                    await asyncio.sleep(.4)
                print("SESSION_CLOSED", flush=True)
            scheduling.run_cancellation_notifications = work
            sched = scheduling.ReminderScheduler(Mock())
            sched.start()
            await stop.wait()
            await sched.shutdown()
            await engine.dispose()
            print("GRACEFUL_EXIT", flush=True)
        asyncio.run(main())
    """)
    import selectors
    proc = subprocess.Popen([sys.executable, "-u", "-c", source],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        assert selector.select(10), "session not opened"
        assert proc.stdout.readline().strip() == "SESSION_OPEN"
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, err
        assert "SESSION_CLOSED" in out and "GRACEFUL_EXIT" in out
        assert "CancelledError" not in err
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
