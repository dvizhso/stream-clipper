"""Подключённые социальные аккаунты и публикации."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

PLATFORMS = ("tiktok", "instagram")
PUBLICATION_STATUSES = ("pending", "publishing", "published", "failed")
OAUTH_STATE_TTL_MINUTES = 20


class SocialAccount(TimestampMixin, Base):
    """OAuth-подключение аккаунта TikTok или Instagram.

    Токены хранятся только в зашифрованном виде (encrypted_tokens).
    """

    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint("platform", name="uq_social_accounts_platform"),
        CheckConstraint("platform IN ('tiktok', 'instagram')", name="platform"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    account_name: Mapped[str | None] = mapped_column(String(128))
    external_account_id: Mapped[str | None] = mapped_column(String(128))
    encrypted_tokens: Mapped[str | None] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="disconnected")


class Publication(TimestampMixin, Base):
    """Попытка публикации нарезки на платформе."""

    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint("clip_id", "platform", name="uq_publications_clip_platform"),
        CheckConstraint("platform IN ('tiktok', 'instagram')", name="platform"),
        CheckConstraint(
            "status IN ('pending', 'publishing', 'published', 'failed')", name="status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[int] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    external_post_id: Mapped[str | None] = mapped_column(String(128))
    external_url: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    clip: Mapped["Clip"] = relationship(back_populates="publications")  # type: ignore[name-defined]


class OAuthState(TimestampMixin, Base):
    """Одноразовый state для OAuth-авторизации TikTok/Instagram."""

    __tablename__ = "oauth_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


if TYPE_CHECKING:
    from app.models.clip import Clip
