"""Отслеживаемые стримеры и статус разрешения на использование контента."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.stream import Stream


class PermissionStatus(StrEnum):
    """Статус проверки права на использование материала стримера."""

    UNKNOWN = "unknown"
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"


class Streamer(TimestampMixin, Base):
    """Стример (канал Twitch) и параметры разрешения на обработку его контента."""

    __tablename__ = "streamers"
    __table_args__ = (
        CheckConstraint(
            "permission_status IN ('unknown', 'pending', 'verified', 'rejected')",
            name="permission_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    twitch_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    channel_url: Mapped[str] = mapped_column(String(255), nullable=False)
    language: Mapped[str | None] = mapped_column(String(8))

    tracking_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    permission_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=PermissionStatus.UNKNOWN.value
    )
    permission_source: Mapped[str | None] = mapped_column(String(255))
    permission_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    permission_notes: Mapped[str | None] = mapped_column(Text)
    editing_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    redistribution_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    streams: Mapped[list["Stream"]] = relationship(
        back_populates="streamer", cascade="all, delete-orphan", passive_deletes=True
    )
