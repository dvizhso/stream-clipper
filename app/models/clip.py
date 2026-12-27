"""Нарезки, их настройки оформления и метаданные."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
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

from app.models.base import Base, TimestampMixin
from app.models.stream import StreamStatus

if TYPE_CHECKING:
    from app.models.banner import Banner
    from app.models.history import ClipEvent
    from app.models.moment import Moment
    from app.models.social import Publication


class Clip(TimestampMixin, Base):
    """Готовая или обрабатываемая вертикальная нарезка."""

    __tablename__ = "clips"
    __table_args__ = (
        CheckConstraint("duration IS NULL OR duration > 0", name="positive_duration"),
        Index("ix_clips_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    moment_id: Mapped[int] = mapped_column(
        ForeignKey("moments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str | None] = mapped_column(Text)
    thumbnail_path: Mapped[str | None] = mapped_column(Text)
    duration: Mapped[float | None] = mapped_column(Float)
    # Границы фрагмента в исходном видео (в секундах); меняются при ручной обрезке
    source_start: Mapped[float | None] = mapped_column(Float)
    source_end: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=StreamStatus.DISCOVERED.value
    )
    error_message: Mapped[str | None] = mapped_column(Text)

    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    moment: Mapped["Moment"] = relationship(back_populates="clips")
    settings: Mapped["ClipSettings | None"] = relationship(
        back_populates="clip", uselist=False, cascade="all, delete-orphan", passive_deletes=True
    )
    clip_metadata: Mapped["ClipMetadata | None"] = relationship(
        back_populates="clip", uselist=False, cascade="all, delete-orphan", passive_deletes=True
    )
    publications: Mapped[list["Publication"]] = relationship(
        back_populates="clip", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list["ClipEvent"]] = relationship(back_populates="clip")


class ClipSettings(TimestampMixin, Base):
    """Настройки кадрирования, субтитров и баннера для конкретной нарезки."""

    __tablename__ = "clip_settings"
    __table_args__ = (
        CheckConstraint(
            "crop_template IN ('auto_face', 'facecam_top', 'facecam_overlay', 'blurred_background')",
            name="crop_template",
        ),
        CheckConstraint(
            "subtitle_style IN ('classic_white', 'outlined', 'keywords', 'dynamic')",
            name="subtitle_style",
        ),
        CheckConstraint(
            "banner_duration IS NULL OR banner_duration > 0", name="positive_banner_duration"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[int] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    crop_template: Mapped[str] = mapped_column(String(32), nullable=False, default="auto_face")
    subtitle_style: Mapped[str] = mapped_column(
        String(32), nullable=False, default="classic_white"
    )
    subtitles_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    language: Mapped[str | None] = mapped_column(String(8))

    banner_id: Mapped[int | None] = mapped_column(
        ForeignKey("banners.id", ondelete="SET NULL"), nullable=True
    )
    banner_duration: Mapped[float | None] = mapped_column(Float)
    banner_start_seconds: Mapped[float | None] = mapped_column(Float)
    banner_placement: Mapped[str] = mapped_column(String(16), nullable=False, default="top_right")

    clip: Mapped["Clip"] = relationship(back_populates="settings")
    banner: Mapped["Banner | None"] = relationship()


class ClipMetadata(TimestampMixin, Base):
    """Описание, альтернативные варианты, хэштеги и язык публикации нарезки."""

    __tablename__ = "metadata"
    __table_args__ = (UniqueConstraint("clip_id", name="uq_metadata_clip"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[int] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text)
    alternative_descriptions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    hashtags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    language: Mapped[str | None] = mapped_column(String(8))
    title: Mapped[str | None] = mapped_column(String(255))

    clip: Mapped["Clip"] = relationship(back_populates="clip_metadata")
