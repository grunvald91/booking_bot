"""
Планировщик задач для автоматической отправки напоминаний
"""
import asyncio
import logging
from datetime import datetime
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from aiogram import Bot
from bot.services.cancellation_notification_worker import run_cancellation_notifications
from bot.services.notifications import check_and_send_reminders, auto_complete_bookings, check_and_send_subscription_reminders, expire_unpaid_bookings

logger = logging.getLogger(__name__)
DRAIN_TIMEOUT = 35
CANCEL_TIMEOUT = 5


class ReminderScheduler:
    """Планировщик напоминаний"""

    def __init__(self, bot: Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()
        self._stopping = asyncio.Event()
        self._active = set()
        self._shutdown_lock = asyncio.Lock()

    async def _run_tracked(self, job):
        # A job can already be submitted to the executor when pause() runs.
        # The gate prevents it from starting any work during shutdown.
        if self._stopping.is_set():
            return
        task = asyncio.current_task()
        self._active.add(task)
        try:
            await job()
        finally:
            self._active.discard(task)

    async def _run_cancellations(self):
        await run_cancellation_notifications(should_stop=self._stopping.is_set)

    def start(self):
        """Запуск планировщика"""
        # Проверяем напоминания и завершаем записи каждые 5 минут
        self.scheduler.add_job(
            self._run_tracked,
            args=(self._check_reminders,),
            trigger=IntervalTrigger(minutes=5),
            id='check_reminders',
            name='Check and send reminders',
            replace_existing=True
        )

        # Отменяем неоплаченные брони каждые 2 минуты
        self.scheduler.add_job(
            self._run_tracked,
            args=(self._expire_unpaid_bookings,),
            trigger=IntervalTrigger(minutes=2),
            id='expire_unpaid_bookings',
            name='Expire unpaid bookings',
            replace_existing=True
        )

        # Проверяем истекающие абонементы каждый час
        self.scheduler.add_job(
            self._run_tracked,
            args=(self._check_subscription_expiry,),
            trigger=IntervalTrigger(hours=1),
            id='check_subscription_expiry',
            name='Check subscription expiry',
            replace_existing=True
        )

        # Persistent client cancellation deliveries; recover immediately at startup.
        self.scheduler.add_job(
            self._run_tracked,
            args=(self._run_cancellations,),
            trigger=IntervalTrigger(seconds=5),
            id='client_cancellation_outbox',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(self.scheduler.timezone),
        )

        self.scheduler.start()
        logger.info("Reminder scheduler started")

    async def _check_reminders(self):
        """Обертка для проверки напоминаний и автозавершения записей"""
        try:
            await check_and_send_reminders(self.bot)
            await auto_complete_bookings()
        except Exception as e:
            logger.error(f"Error in reminder scheduler: {e}")

    async def _expire_unpaid_bookings(self):
        """Автоотмена неоплаченных броней старше 10 минут"""
        try:
            await expire_unpaid_bookings(self.bot)
        except Exception as e:
            logger.error(f"Error in expire_unpaid_bookings: {e}")

    async def _check_subscription_expiry(self):
        """Проверка истекающих абонементов"""
        try:
            await check_and_send_subscription_reminders(self.bot)
        except Exception as e:
            logger.error(f"Error in subscription expiry check: {e}")

    async def shutdown(self):
        """Stop accepting jobs, finish in-flight work, then cancel stragglers."""
        async with self._shutdown_lock:
            self._stopping.set()
            if not self.scheduler.running:
                return
            self.scheduler.pause()
            pending = set(self._active)
            if pending:
                _, pending = await asyncio.wait(pending, timeout=DRAIN_TIMEOUT)
            if pending:
                logger.warning("Cancelling %d background jobs after drain timeout", len(pending))
            # AsyncIOExecutor cancels outstanding jobs on shutdown regardless
            # of its wait flag. Let it cancel once, then await their async
            # finalizers; a second cancellation can interrupt session cleanup.
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)
            if pending:
                _, pending = await asyncio.wait(pending, timeout=CANCEL_TIMEOUT)
                if pending:
                    logger.error("%d background jobs did not finish cancellation", len(pending))
            logger.info("Reminder scheduler stopped")
