"""Стримы (источники видео), статусы обработки и обработанные интервалы."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, utcnow

if TYPE_CHECKING:
    from app.models.moment import Moment
    from app.models.streamer import Streamer


class StreamStatus(StrEnum):
    """Возможные статусы стрима и нарезки в очереди обработки."""

    DISCOVERED = "discovered"
    ANALYZING = "analyzing"
    PROCESSING = "processing"
    READY_FOR_REVIEW = "ready_for_review"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    READY_TO_PUBLISH = "ready_to_publish"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    PUBLISHING_FAILED = "publishing_failed"
    SAVED_WITHOUT_PUBLISHING = "saved_without_publishing"
    FAILED = "failed"


SOURCE_TYPES = ("vod", "clip", "direct", "upload")


class Stream(TimestampMixin, Base):
    """Источник видео: VOD, клип Twitch, файл от автора и т. п."""

    __tablename__ = "streams"
    __table_args__ = (
        UniqueConstraint("streamer_id", "source_id", "source_type", name="uq_streams_source"),
        CheckConstraint(
            "source_type IN ('vod', 'clip', 'direct', 'upload')", name="source_type"
        ),
        Index("ix_streams_streamer_status", "streamer_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    streamer_id: Mapped[int] = mapped_column(
        ForeignKey("streamers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False, default="vod")
    title: Mapped[str | None] = mapped_column(String(255))
    source_url: Mapped[str | None] = mapped_column(Text)
    # Путь к локальному файлу относительно storage_dir (для загрузок и разрешённых источников)
    source_path: Mapped[str | None] = mapped_column(Text)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=StreamStatus.DISCOVERED.value, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text)

    streamer: Mapped["Streamer"] = relationship(back_populates="streams")
    moments: Mapped[list["Moment"]] = relationship(
        back_populates="stream", cascade="all, delete-orphan", passive_deletes=True
    )
    processed_intervals: Mapped[list["ProcessedInterval"]] = relationship(
        back_populates="stream", cascade="all, delete-orphan", passive_deletes=True
    )


class ProcessedInterval(Base):
    """Уже обработанный интервал стрима — защита от повторного создания нарезок."""

    __tablename__ = "processed_intervals"
    __table_args__ = (
        UniqueConstraint("stream_id", "start_time", "end_time", name="uq_processed_intervals_range"),
        CheckConstraint("end_time > start_time", name="valid_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stream_id: Mapped[int] = mapped_column(
        ForeignKey("streams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_time: Mapped[float] = mapped_column(Float, nullable=False)
    end_time: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    stream: Mapped["Stream"] = relationship(back_populates="processed_intervals")
