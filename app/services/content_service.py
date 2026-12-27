"""Запросы данных для разделов меню (без изменения состояния)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Banner,
    Clip,
    ClipMetadata,
    Moment,
    Publication,
    SocialAccount,
    Stream,
    Streamer,
)
from app.services.stats_service import PENDING_REVIEW_STATUSES


@dataclass(frozen=True)
class PendingClipView:
    id: int
    streamer_name: str
    score: int
    category: str | None
    status: str
    duration: float | None
    created_at: datetime | None
    error_message: str | None = None


@dataclass(frozen=True)
class StreamerView:
    id: int
    username: str
    channel_url: str
    language: str | None
    tracking_enabled: bool
    permission_status: str
    created_at: datetime | None
    twitch_id: str | None = None
    permission_source: str | None = None
    permission_notes: str | None = None
    permission_verified_at: datetime | None = None
    editing_allowed: bool = False
    redistribution_allowed: bool = False


@dataclass(frozen=True)
class BannerView:
    id: int
    name: str
    type: str
    enabled: bool
    default_enabled: bool
    placement: str = "top_right"
    file_size_bytes: int | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class MetadataView:
    clip_id: int
    description: str | None
    hashtags: tuple[str, ...]
    language: str | None
    updated_at: datetime | None


@dataclass(frozen=True)
class PublicationView:
    clip_id: int
    platform: str
    status: str
    error_message: str | None
    published_at: datetime | None
    created_at: datetime | None
    external_url: str | None = None
    external_post_id: str | None = None
    account_name: str | None = None


@dataclass(frozen=True)
class SocialAccountView:
    platform: str
    account_name: str | None
    connection_status: str
    id: int = 0
    is_active: bool = False


def list_pending_clips(session: Session, limit: int = 10) -> list[PendingClipView]:
    """Нарезки, ожидающие проверки владельцем."""
    stmt = (
        select(Clip, Moment, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
        .where(Clip.status.in_(PENDING_REVIEW_STATUSES))
        .order_by(Clip.created_at.desc(), Clip.id.desc())
        .limit(limit)
    )
    rows = session.execute(stmt).all()
    return [
        PendingClipView(
            id=clip.id,
            streamer_name=streamer.username,
            score=moment.score,
            category=moment.category,
            status=clip.status,
            duration=clip.duration,
            created_at=clip.created_at,
        )
        for clip, moment, streamer in rows
    ]


def list_failed_clips(session: Session, limit: int = 10) -> list[PendingClipView]:
    """Нарезки, сборка которых завершилась ошибкой (можно повторить)."""
    stmt = (
        select(Clip, Moment, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
        .where(Clip.status == "failed")
        .order_by(Clip.updated_at.desc(), Clip.id.desc())
        .limit(limit)
    )
    rows = session.execute(stmt).all()
    return [
        PendingClipView(
            id=clip.id,
            streamer_name=streamer.username,
            score=moment.score,
            category=moment.category,
            status=clip.status,
            duration=clip.duration,
            created_at=clip.created_at,
            error_message=clip.error_message,
        )
        for clip, moment, streamer in rows
    ]


def list_streamers(session: Session, limit: int = 50) -> list[StreamerView]:
    streamers = session.scalars(
        select(Streamer).order_by(Streamer.created_at.desc(), Streamer.id.desc()).limit(limit)
    ).all()
    return [
        StreamerView(
            id=item.id,
            username=item.username,
            channel_url=item.channel_url,
            language=item.language,
            tracking_enabled=item.tracking_enabled,
            permission_status=item.permission_status,
            created_at=item.created_at,
            twitch_id=item.twitch_id,
            permission_source=item.permission_source,
            permission_notes=item.permission_notes,
            permission_verified_at=item.permission_verified_at,
            editing_allowed=item.editing_allowed,
            redistribution_allowed=item.redistribution_allowed,
        )
        for item in streamers
    ]


def list_banners(session: Session) -> list[BannerView]:
    banners = session.scalars(select(Banner).order_by(Banner.created_at.desc(), Banner.id.desc())).all()
    return [
        BannerView(
            id=item.id,
            name=item.name,
            type=item.type,
            enabled=item.enabled,
            default_enabled=item.default_enabled,
            placement=item.placement,
            file_size_bytes=item.file_size_bytes,
            created_at=item.created_at,
        )
        for item in banners
    ]


def get_default_banner_name(session: Session) -> str | None:
    banner = session.scalar(
        select(Banner)
        .where(Banner.default_enabled.is_(True), Banner.enabled.is_(True))
        .order_by(Banner.id.asc())
        .limit(1)
    )
    return banner.name if banner is not None else None


def list_recent_metadata(session: Session, limit: int = 3) -> list[MetadataView]:
    rows = session.scalars(
        select(ClipMetadata)
        .order_by(ClipMetadata.updated_at.desc(), ClipMetadata.id.desc())
        .limit(limit)
    ).all()
    return [
        MetadataView(
            clip_id=row.clip_id,
            description=row.description,
            hashtags=tuple(str(tag) for tag in (row.hashtags or [])),
            language=row.language,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


def list_social_accounts(session: Session) -> dict[str, list[SocialAccountView]]:
    """Видимые (подключённые или требующие переподключения) аккаунты по платформам."""
    rows = session.scalars(
        select(SocialAccount)
        .where(SocialAccount.connection_status != "disconnected")
        .order_by(SocialAccount.platform.asc(), SocialAccount.id.asc())
    ).all()
    grouped: dict[str, list[SocialAccountView]] = {}
    for account in rows:
        grouped.setdefault(account.platform, []).append(
            SocialAccountView(
                id=account.id,
                platform=account.platform,
                account_name=account.account_name,
                connection_status=account.connection_status,
                is_active=bool(account.is_active),
            )
        )
    return grouped


def list_recent_publications(session: Session, limit: int = 5) -> list[PublicationView]:
    rows = session.scalars(
        select(Publication)
        .order_by(Publication.created_at.desc(), Publication.id.desc())
        .limit(limit)
    ).all()
    return [
        PublicationView(
            clip_id=row.clip_id,
            platform=row.platform,
            status=row.status,
            error_message=row.error_message,
            published_at=row.published_at,
            created_at=row.created_at,
            external_url=row.external_url,
            external_post_id=row.external_post_id,
            account_name=row.account_name,
        )
        for row in rows
    ]
