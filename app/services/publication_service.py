"""Постановка публикаций в очередь, их выполнение и восстановление после сбоев.

Публикация привязана к конкретному аккаунту платформы (Publication.account_id):
на одну платформу можно подключить несколько аккаунтов и публиковать нарезку
в выбранный или активный аккаунт.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.context import AppContext
from app.models import (
    Clip,
    ClipEvent,
    ClipMetadata,
    Moment,
    Publication,
    SocialAccount,
    Stream,
    Streamer,
)
from app.models.base import utcnow
from app.publishing.publisher import (
    PublishingAuthError,
    PublishingError,
    publish_publication,
)
from app.services import account_service
from app.services.settings_service import get_all_settings

logger = logging.getLogger(__name__)

PLATFORM_NAMES: dict[str, str] = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "youtube": "YouTube Shorts",
}
PLATFORMS: tuple[str, ...] = tuple(PLATFORM_NAMES)
_PLATFORM_SETTING = {
    "tiktok": "tiktok_publishing_enabled",
    "instagram": "instagram_publishing_enabled",
    "youtube": "youtube_publishing_enabled",
}
INTERRUPTED_MESSAGE = (
    "Публикация была прервана перезапуском бота. Проверьте аккаунт платформы вручную: "
    "возможно, видео уже опубликовано. Повторяйте публикацию только если уверены, что её нет."
)


class PublicationError(RuntimeError):
    """Ошибка действия с публикацией (русский текст для пользователя)."""


@dataclass(frozen=True)
class AccountPublicationOption:
    """Аккаунт платформы и статус публикации нарезки в него."""

    account_id: int
    account_name: str
    is_active: bool
    connection_status: str
    publication_status: str | None = None
    publication_error: str | None = None
    publication_id: int | None = None


@dataclass(frozen=True)
class ApprovedClipPublicationView:
    clip_id: int
    streamer_name: str
    score: int
    clip_status: str
    duration: float | None
    tiktok_status: str | None
    instagram_status: str | None
    tiktok_error: str | None
    instagram_error: str | None
    tiktok_enabled: bool
    instagram_enabled: bool
    tiktok_connected: bool
    instagram_connected: bool
    youtube_status: str | None = None
    youtube_error: str | None = None
    youtube_enabled: bool = False
    youtube_connected: bool = False
    tiktok_accounts: tuple[AccountPublicationOption, ...] = ()
    instagram_accounts: tuple[AccountPublicationOption, ...] = ()
    youtube_accounts: tuple[AccountPublicationOption, ...] = ()

    def accounts_for(self, platform: str) -> tuple[AccountPublicationOption, ...]:
        if platform == "tiktok":
            return self.tiktok_accounts
        if platform == "instagram":
            return self.instagram_accounts
        if platform == "youtube":
            return self.youtube_accounts
        return ()

    def status_for(self, platform: str) -> str | None:
        return getattr(self, f"{platform}_status", None)

    def error_for(self, platform: str) -> str | None:
        return getattr(self, f"{platform}_error", None)

    def enabled_for(self, platform: str) -> bool:
        return bool(getattr(self, f"{platform}_enabled", False))

    def connected_for(self, platform: str) -> bool:
        return bool(getattr(self, f"{platform}_connected", False))

    @property
    def has_publications(self) -> bool:
        if any(self.status_for(platform) is not None for platform in PLATFORMS):
            return True
        return any(
            option.publication_status is not None
            for platform in PLATFORMS
            for option in self.accounts_for(platform)
        )


def _add_event(session: Session, clip_id: int, action: str, details: dict | None = None) -> None:
    session.add(ClipEvent(clip_id=clip_id, action=action, details=details))


def connected_accounts(session: Session) -> dict[str, SocialAccount]:
    """Активные (или первые подключённые) аккаунты каждой платформы."""
    result: dict[str, SocialAccount] = {}
    for platform in PLATFORMS:
        account = account_service.get_active_account(session, platform)
        if account is not None:
            result[platform] = account
    return result


def refresh_clip_publication_status(session: Session, clip_id: int) -> str | None:
    """Пересчитывает итоговый статус нарезки по ее публикациям."""
    clip = session.get(Clip, clip_id)
    if clip is None:
        return None
    publications = list(
        session.scalars(select(Publication).where(Publication.clip_id == clip_id)).all()
    )
    if not publications:
        return clip.status
    statuses = [item.status for item in publications]
    if "published" in statuses:
        clip.status = "published"
    elif "publishing" in statuses:
        clip.status = "publishing"
    elif "pending" in statuses:
        clip.status = "ready_to_publish"
    elif "failed" in statuses:
        clip.status = "publishing_failed"
    elif clip.status in ("publishing", "ready_to_publish", "publishing_failed", "published"):
        clip.status = "saved_without_publishing"
    session.flush()
    return clip.status


def queue_publication(
    session: Session,
    clip_id: int,
    platform: str,
    account_id: int | None = None,
) -> Publication:
    """Явное подтверждение публикации в выбранный (или активный) аккаунт платформы."""
    if platform not in PLATFORM_NAMES:
        raise PublicationError("Неизвестная платформа публикации.")
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise PublicationError("Нарезка не найдена.")
    if clip.status not in (
        "approved",
        "saved_without_publishing",
        "ready_to_publish",
        "publishing",
        "publishing_failed",
        "published",
    ):
        raise PublicationError(
            "Сначала одобрите нарезку в разделе «🎬 Новые нарезки», затем подтвердите публикацию."
        )
    if not clip.file_path:
        raise PublicationError("У нарезки нет готового видеофайла.")
    label = PLATFORM_NAMES[platform]
    values = get_all_settings(session)
    if not values.get(_PLATFORM_SETTING[platform], False):
        raise PublicationError(
            f"Публикация в {label} отключена. Включите её в «⚙️ Настройки»."
        )
    account = account_service.get_account(session, platform, account_id)
    if account is None:
        raise PublicationError(
            f"Аккаунт {label} не подключён. Подключите его в разделе «📤 Публикации»."
        )
    account_name = account.account_name or label
    if account.connection_status == "expired":
        raise PublicationError(
            f"Срок действия токена {label} (аккаунт {account_name}) истёк. "
            "Подключите аккаунт заново в разделе «📤 Публикации»."
        )
    if account.connection_status != "connected":
        raise PublicationError(
            f"Аккаунт {label} ({account_name}) не подключён. Подключите его в разделе «📤 Публикации»."
        )

    publication = session.scalar(
        select(Publication).where(
            Publication.clip_id == clip_id,
            Publication.platform == platform,
            Publication.account_id == account.id,
        )
    )
    if publication is None:
        # Старые записи без привязки к аккаунту переиспользуем для активного аккаунта.
        legacy = session.scalar(
            select(Publication).where(
                Publication.clip_id == clip_id,
                Publication.platform == platform,
                Publication.account_id.is_(None),
            )
        )
        if legacy is not None:
            legacy.account_id = account.id
            legacy.account_name = account.account_name
            publication = legacy
            session.flush()

    if publication is not None:
        if publication.status == "published":
            raise PublicationError(
                f"Нарезка уже опубликована в {label} (аккаунт {account_name}) — повторная публикация не нужна."
            )
        if publication.status == "publishing":
            raise PublicationError(f"Публикация в {label} (аккаунт {account_name}) уже выполняется.")
        if publication.status == "pending":
            raise PublicationError(
                f"Публикация в {label} (аккаунт {account_name}) уже подтверждена и ожидает выполнения."
            )
        # failed → явная повторная попытка
        publication.status = "pending"
        publication.account_id = account.id
        publication.account_name = account.account_name
        publication.error_message = None
        publication.external_post_id = None
        publication.external_url = None
        publication.published_at = None
        _add_event(
            session,
            clip_id,
            "publication_retry_confirmed",
            {
                "platform": platform,
                "publication_id": publication.id,
                "account_id": account.id,
                "account_name": account.account_name,
            },
        )
    else:
        publication = Publication(
            clip_id=clip_id,
            platform=platform,
            status="pending",
            account_id=account.id,
            account_name=account.account_name,
        )
        session.add(publication)
        session.flush()
        _add_event(
            session,
            clip_id,
            "publication_confirmed",
            {
                "platform": platform,
                "publication_id": publication.id,
                "account_id": account.id,
                "account_name": account.account_name,
            },
        )
    clip.status = "ready_to_publish"
    clip.error_message = None
    session.flush()
    return publication


def _clip_summary_row(session: Session, clip_id: int):
    return session.execute(
        select(Clip, Moment, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
        .where(Clip.id == clip_id)
    ).first()


def get_approved_clip_view(session: Session, clip_id: int) -> ApprovedClipPublicationView | None:
    row = _clip_summary_row(session, clip_id)
    if row is None:
        return None
    clip, moment, streamer = row
    values = get_all_settings(session)
    publications = list(
        session.scalars(select(Publication).where(Publication.clip_id == clip_id)).all()
    )
    by_account = {
        (item.platform, item.account_id): item
        for item in publications
        if item.account_id is not None
    }
    legacy = {
        item.platform: item for item in publications if item.account_id is None
    }

    platform_kwargs: dict[str, object] = {}
    for platform in PLATFORMS:
        accounts = account_service.visible_accounts(session, platform)
        active = account_service.get_active_account(session, platform)
        options: list[AccountPublicationOption] = []
        for account in accounts:
            item = by_account.get((platform, account.id))
            if item is None and legacy.get(platform) is not None and active is not None and account.id == active.id:
                item = legacy[platform]
            options.append(
                AccountPublicationOption(
                    account_id=account.id,
                    account_name=account.account_name or PLATFORM_NAMES[platform],
                    is_active=bool(active is not None and account.id == active.id),
                    connection_status=account.connection_status,
                    publication_status=item.status if item is not None else None,
                    publication_error=item.error_message if item is not None else None,
                    publication_id=item.id if item is not None else None,
                )
            )
        active_publication = None
        if active is not None:
            active_publication = by_account.get((platform, active.id)) or legacy.get(platform)
        else:
            active_publication = legacy.get(platform)
        platform_kwargs[f"{platform}_status"] = (
            active_publication.status if active_publication is not None else None
        )
        platform_kwargs[f"{platform}_error"] = (
            active_publication.error_message if active_publication is not None else None
        )
        platform_kwargs[f"{platform}_enabled"] = bool(values.get(_PLATFORM_SETTING[platform], False))
        platform_kwargs[f"{platform}_connected"] = bool(
            active is not None and active.connection_status == "connected"
        )
        platform_kwargs[f"{platform}_accounts"] = tuple(options)

    return ApprovedClipPublicationView(
        clip_id=clip.id,
        streamer_name=streamer.username,
        score=moment.score,
        clip_status=clip.status,
        duration=clip.duration,
        **platform_kwargs,  # type: ignore[arg-type]
    )


def list_clips_for_publication(session: Session, limit: int = 10) -> list[ApprovedClipPublicationView]:
    """Одобренные нарезки и нарезки с публикациями — для раздела «📤 Публикации»."""
    clip_ids = list(
        session.scalars(
            select(Clip.id)
            .where(
                (Clip.status.in_(("approved", "saved_without_publishing", "ready_to_publish", "publishing", "publishing_failed", "published")))
                | (Clip.publications.any())
            )
            .order_by(Clip.updated_at.desc(), Clip.id.desc())
            .limit(limit)
        ).all()
    )
    views: list[ApprovedClipPublicationView] = []
    for clip_id in clip_ids:
        view = get_approved_clip_view(session, clip_id)
        if view is not None:
            views.append(view)
    return views


def claim_next_pending_publication(session: Session) -> int | None:
    """Переводит следующую подтверждённую публикацию в статус «publishing»."""
    publication = session.scalar(
        select(Publication)
        .where(Publication.status == "pending")
        .order_by(Publication.id.asc())
        .limit(1)
    )
    if publication is None:
        return None
    publication.status = "publishing"
    publication.error_message = None
    clip = session.get(Clip, publication.clip_id)
    if clip is not None:
        clip.status = "publishing"
        clip.error_message = None
    _add_event(
        session,
        publication.clip_id,
        "publication_started",
        {
            "platform": publication.platform,
            "publication_id": publication.id,
            "account_id": publication.account_id,
            "account_name": publication.account_name,
        },
    )
    session.flush()
    return publication.id


def mark_publication_success(session: Session, publication_id: int, outcome) -> None:
    publication = session.get(Publication, publication_id)
    if publication is None:
        return
    publication.status = "published"
    publication.external_post_id = outcome.external_post_id
    publication.external_url = outcome.external_url
    publication.published_at = utcnow()
    publication.error_message = None
    _add_event(
        session,
        publication.clip_id,
        "publication_succeeded",
        {
            "platform": publication.platform,
            "external_post_id": outcome.external_post_id,
            "external_url": outcome.external_url,
            "account_id": publication.account_id,
            "account_name": publication.account_name,
            "note": getattr(outcome, "note", None),
        },
    )
    refresh_clip_publication_status(session, publication.clip_id)
    session.flush()


def mark_publication_failed(session: Session, publication_id: int, message: str) -> None:
    publication = session.get(Publication, publication_id)
    if publication is None:
        return
    publication.status = "failed"
    publication.error_message = (message or "Неизвестная ошибка публикации")[:1000]
    _add_event(
        session,
        publication.clip_id,
        "publication_failed",
        {
            "platform": publication.platform,
            "error": publication.error_message,
            "account_id": publication.account_id,
            "account_name": publication.account_name,
        },
    )
    refresh_clip_publication_status(session, publication.clip_id)
    session.flush()


async def _safe_notify(notifier: Callable[[str], Awaitable[None]] | None, text: str) -> None:
    if notifier is None:
        return
    try:
        await notifier(text)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось отправить уведомление в Telegram")


async def process_pending_publications(
    ctx: AppContext,
    *,
    limit: int = 5,
    notifier: Callable[[str], Awaitable[None]] | None = None,
) -> int:
    """Выполняет подтверждённые публикации. Возвращает число обработанных попыток."""
    processed = 0
    for _ in range(limit):
        with ctx.session() as session:
            publication_id = claim_next_pending_publication(session)
            publication = session.get(Publication, publication_id) if publication_id else None
            platform = publication.platform if publication is not None else ""
            clip_id = publication.clip_id if publication is not None else 0
            account_name = publication.account_name if publication is not None else None
        if publication_id is None:
            break
        processed += 1
        platform_name = PLATFORM_NAMES.get(platform, platform)
        account_line = f"\nАккаунт: {account_name}" if account_name else ""
        try:
            outcome = await publish_publication(ctx, publication_id)
        except PublishingAuthError as exc:
            message = str(exc)
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            logger.warning("Publication %s auth error: %s", publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}"
                f"{account_line}\n"
                "Исправьте причину и подтвердите повторную попытку в разделе «📤 Публикации».",
            )
        except PublishingError as exc:
            message = str(exc)
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            logger.warning("Publication %s failed: %s", publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}"
                f"{account_line}\n"
                "Исправьте причину и подтвердите повторную попытку в разделе «📤 Публикации».",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected publication error for publication_id=%s", publication_id)
            message = f"Внутренняя ошибка публикации: {type(exc).__name__}"
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}"
                f"{account_line}",
            )
        else:
            with ctx.session() as session:
                mark_publication_success(session, publication_id, outcome)
            logger.info(
                "Publication %s succeeded on %s (post_id=%s)",
                publication_id,
                outcome.platform,
                outcome.external_post_id,
            )
            link_line = f"\nСсылка: {outcome.external_url}" if outcome.external_url else ""
            note_line = f"\nПримечание: {outcome.note}" if getattr(outcome, "note", None) else ""
            await _safe_notify(
                notifier,
                f"✅ {platform_name} подтвердил публикацию нарезки #{clip_id}.\n"
                f"ID публикации: {outcome.external_post_id}{link_line}{account_line}{note_line}",
            )
    return processed


def recover_interrupted_publications(ctx: AppContext) -> int:
    """Помечает прерванные перезапуском публикации как failed (без авто-повтора)."""
    count = 0
    with ctx.session() as session:
        rows = list(
            session.scalars(select(Publication).where(Publication.status == "publishing")).all()
        )
        for publication in rows:
            mark_publication_failed(session, publication.id, INTERRUPTED_MESSAGE)
            count += 1
    if count:
        logger.warning("Recovered %s interrupted publication(s) as failed", count)
    return count
