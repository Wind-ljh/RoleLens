"""Admin analytics event models: anonymous page views & AI feature usage."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class PageViewEvent(Base):
    """Lightweight anonymous/authenticated page view log bucketed by UTC+8 calendar day."""

    __tablename__ = "page_view_events"
    __table_args__ = (
        Index("ix_page_view_events_date_visitor", "event_date", "visitor_id"),
        Index("ix_page_view_events_date_path", "event_date", "path"),
        Index("ix_page_view_events_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    visitor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Soft reference to users.id (no hard FK to stay safe across tests and account deletion)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    path: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AIUsageEvent(Base):
    """Per-call AI core feature telemetry for daily admin analytics."""

    __tablename__ = "ai_usage_events"
    __table_args__ = (
        Index("ix_ai_usage_events_date_feature", "event_date", "feature"),
        Index("ix_ai_usage_events_user_date", "user_id", "event_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Soft reference to users.id / profile id
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    feature: Mapped[str] = mapped_column(String(64), nullable=False)
    action_detail: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
