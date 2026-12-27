"""История действий с нарезками."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, utcnow

if TYPE_CHECKING:
    from app.models.clip import Clip


class ClipEvent(Base):
    """Событие в жизненном цикле нарезки: обработка, одобрение, публикация и т. д."""

    __tablename__ = "clip_events"
    __table_args__ = (Index("ix_clip_events_clip_created", "clip_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[int | None] = mapped_column(
        ForeignKey("clips.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    clip: Mapped["Clip | None"] = relationship(back_populates="events")
