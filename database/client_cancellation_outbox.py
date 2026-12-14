"""Durable outbox for ordinary authenticated client cancellation only."""
from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from database.models import Base
from datetime_utils import utc_now


class CancellationEvent(Base):
    __tablename__ = "client_cancellation_events"
    # Retain audit even if the booking is later removed. Version distinguishes
    # a legitimate future cancellation if a booking is reopened by staff.
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(Integer)
    booking_version: Mapped[int] = mapped_column(Integer)
    business_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    __table_args__ = (
        UniqueConstraint("booking_id", "booking_version", name="uq_client_cancel_event_version"),
    )


class CancellationDelivery(Base):
    __tablename__ = "client_cancellation_deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("client_cancellation_events.id", ondelete="CASCADE"))
    audience: Mapped[str] = mapped_column(String(12))
    channel: Mapped[str] = mapped_column(String(12))
    recipient_id: Mapped[int] = mapped_column(BigInteger)  # Telegram chat or push subscription id
    payload: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    lease_token: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    __table_args__ = (
        UniqueConstraint("event_id", "audience", "channel", "recipient_id", name="uq_client_cancel_recipient"),
        Index("ix_client_cancel_delivery_due", "state", "next_attempt_at", "id"),
    )


async def create_outbox_tables(connection):
    """Additive, idempotent migration, before either service accepts requests."""
    await connection.run_sync(lambda conn: Base.metadata.create_all(
        conn, tables=[CancellationEvent.__table__, CancellationDelivery.__table__]
    ))
