"""Найденные интересные моменты стримов."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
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

from app.models.base import Base, utcnow

if TYPE_CHECKING:
    from app.models.clip import Clip
    from app.models.stream import Stream


class Moment(Base):
    """Потенциально интересный фрагмент стрима с оценкой и объяснением выбора."""

    __tablename__ = "moments"
    __table_args__ = (
        UniqueConstraint("stream_id", "start_time", "end_time", name="uq_moments_stream_range"),
        CheckConstraint("end_time > start_time", name="valid_range"),
        CheckConstraint("score >= 0 AND score <= 100", name="score_range"),
        CheckConstraint("start_time >= 0", name="start_non_negative"),
        Index("ix_moments_stream_score", "stream_id", "score"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stream_id: Mapped[int] = mapped_column(
        ForeignKey("streams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_time: Mapped[float] = mapped_column(Float, nullable=False)
    end_time: Mapped[float] = mapped_column(Float, nullable=False)
    category: Mapped[str | None] = mapped_column(String(64))
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    explanation: Mapped[str | None] = mapped_column(Text)
    transcript: Mapped[str | None] = mapped_column(Text)
    # Детализация оценки по пяти сигналам (0–20 каждый) и признаки
    score_details: Mapped[dict | None] = mapped_column(JSON)
    # Тайминговая расшифровка речи (сегменты и слова) для субтитров
    transcript_segments: Mapped[list | None] = mapped_column(JSON)
    language: Mapped[str | None] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    stream: Mapped["Stream"] = relationship(back_populates="moments")
    clips: Mapped[list["Clip"]] = relationship(
        back_populates="moment", cascade="all, delete-orphan", passive_deletes=True
    )
