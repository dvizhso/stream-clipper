"""Библиотека GIF-баннеров и графических наложений."""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

BANNER_TYPES = ("gif", "png", "jpg", "mp4")
BANNER_PLACEMENTS = ("top_left", "top_right", "center", "bottom_left", "bottom_right", "fullscreen")


class Banner(TimestampMixin, Base):
    """Сохранённый баннер: GIF, PNG, JPG или короткое MP4-видео."""

    __tablename__ = "banners"
    __table_args__ = (
        CheckConstraint("type IN ('gif', 'png', 'jpg', 'mp4')", name="type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    file_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    placement: Mapped[str] = mapped_column(String(16), nullable=False, default="top_right")
    default_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
