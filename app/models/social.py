"""Подключённые социальные аккаунты и публикации."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

PLATFORMS = ("tiktok", "instagram", "youtube")
PUBLICATION_STATUSES = ("pending", "publishing", "published", "failed")
OAUTH_STATE_TTL_MINUTES = 20


class SocialAccount(TimestampMixin, Base):
    """OAuth-подключение аккаунта TikTok, Instagram или YouTube.

    На одну платформу можно подключить несколько аккаунтов. Аккаунт с
    is_active=True используется для публикаций по умолчанию (владелец может
    переключать активный аккаунт в разделе «📤 Публикации»).
    Токены хранятся только в зашифрованном виде (encrypted_tokens).
    """

    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint(
            "platform", "external_account_id", name="uq_social_accounts_platform_external"
        ),
        CheckConstraint("platform IN ('tiktok', 'instagram', 'youtube')", name="platform"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    account_name: Mapped[str | None] = mapped_column(String(128))
    external_account_id: Mapped[str | None] = mapped_column(String(128))
    encrypted_tokens: Mapped[str | None] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="disconnected")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class Publication(TimestampMixin, Base):
    """Попытка публикации нарезки на платформе в конкретный аккаунт."""

    __tablename__ = "publications"
    __table_args__ = (
        UniqueConstraint(
            "clip_id", "platform", "account_id", name="uq_publications_clip_platform_account"
        ),
        CheckConstraint("platform IN ('tiktok', 'instagram', 'youtube')", name="platform"),
        CheckConstraint(
            "status IN ('pending', 'publishing', 'published', 'failed')", name="status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[int] = mapped_column(
        ForeignKey("clips.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Снимок имени аккаунта на момент публикации — остаётся в истории,
    # даже если аккаунт позже отключён.
    account_name: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    external_post_id: Mapped[str | None] = mapped_column(String(128))
    external_url: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    clip: Mapped["Clip"] = relationship(back_populates="publications")  # type: ignore[name-defined]
    account: Mapped["SocialAccount | None"] = relationship()


class OAuthState(TimestampMixin, Base):
    """Одноразовый state для OAuth-авторизации TikTok/Instagram/YouTube."""

    __tablename__ = "oauth_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


if TYPE_CHECKING:
    from app.models.clip import Clip
