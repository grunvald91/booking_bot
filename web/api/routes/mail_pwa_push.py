"""Send a privacy-preserving PWA notice for newly correlated campaign replies.

Use the existing central Web Push subscriptions, never a separate mailbox
subscription or a new public push endpoint. The mail worker may run with a
minimal environment; missing central credentials disable delivery safely.
"""
import logging
import os

from sqlalchemy import or_, select

from database.models import PushSubscription, User
from bot.services.push_binding import ACCOUNT_SCOPE
from .owner_mail import mail_gateway_enabled, owner

logger = logging.getLogger(__name__)


def _positive_id(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        return None
    number = int(value)
    return number if 0 < number < 2**63 and str(number) == value else None


async def send_mail_reply_notice(session, matched: int) -> int:
    """Resolve the current platform owner using the existing Mail ACL.

    Never take a recipient, URL or message body from mailbox content. A
    contradictory configuration (two distinct owners) fails closed.
    """
    if type(matched) is not int or matched <= 0:
        return 0
    conditions = []
    raw_user_id = os.getenv('SERVGO_MAIL_OWNER_USER_ID', '')
    raw_telegram_id = os.getenv('SERVGO_MAIL_OWNER_TELEGRAM_ID', '')
    user_id = _positive_id(raw_user_id)
    telegram_id = _positive_id(raw_telegram_id)
    if (raw_user_id and user_id is None) or (raw_telegram_id and telegram_id is None):
        logger.warning('Mail push skipped: invalid owner configuration')
        return 0
    if user_id:
        conditions.append(User.id == user_id)
    if telegram_id:
        conditions.append(User.telegram_id == telegram_id)
    if not conditions:
        return 0
    candidates = list((await session.scalars(select(User).where(or_(*conditions)))).all())
    if (len(candidates) != 1 or not owner(candidates[0]) or
            (user_id is not None and candidates[0].id != user_id) or
            (telegram_id is not None and candidates[0].telegram_id != telegram_id)):
        logger.warning("Mail push skipped: platform owner could not be resolved uniquely")
        return 0
    subscriptions = list((await session.scalars(select(PushSubscription).where(
        PushSubscription.user_id == candidates[0].id,
        PushSubscription.binding_scope == ACCOUNT_SCOPE,
        PushSubscription.is_active.is_(True),
    ))).all())
    if not subscriptions:
        return 0

    from bot.services.webpush import send_webpush_to_subscriptions
    # Go through the canonical JWT-checked entry, not a possibly stale Mail
    # session or one-time ticket. Never expose sender, subject or message text.
    return await send_webpush_to_subscriptions(subscriptions, {
        "title": "Почта ServGo",
        "body": "Обнаружены новые ответы на рассылки. Откройте почтовый кабинет.",
        "url": "/mail",
        "tag": "servgo-mail-replies",
        "event_kind": "mail_replies_detected",
    }, session, ttl=3600)


async def notify_mail_replies(matched: int) -> int:
    if type(matched) is not int or matched <= 0 or not mail_gateway_enabled():
        return 0
    # Do not let the isolated Mail worker connect to a guessed default DB.
    if not os.getenv("DATABASE_URL", "").strip():
        logger.warning("Mail push skipped: central database is not configured in worker")
        return 0
    try:
        from bot.services.webpush import webpush_configured
        if not webpush_configured():
            logger.warning("Mail push skipped: VAPID is not configured in worker")
            return 0
        from ..database import async_session
        async with async_session() as session:
            sent = await send_mail_reply_notice(session, matched)
            await session.commit()
            return sent
    except Exception as exc:
        # The correlation has already been committed. Never undo it, retry
        # SMTP, or log email content/credentials on notification failure.
        logger.warning("Mail reply push failed: %s", type(exc).__name__)
        return 0
