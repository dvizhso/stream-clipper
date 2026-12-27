"""Постановка публикаций в очередь, их выполнение и восстановление после сбоев."""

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
from app.services.settings_service import get_all_settings

logger = logging.getLogger(__name__)

PLATFORM_NAMES: dict[str, str] = {"tiktok": "TikTok", "instagram": "Instagram"}
_PLATFORM_SETTING = {
    "tiktok": "tiktok_publishing_enabled",
    "instagram": "instagram_publishing_enabled",
}
INTERRUPTED_MESSAGE = (
    "Публикация была прервана перезапуском бота. Проверьте аккаунт платформы вручную: "
    "возможно, видео уже опубликовано. Повторяйте публикацию только если уверены, что её нет."
)


class PublicationError(RuntimeError):
    """Ошибка действия с публикацией (русский текст для пользователя)."""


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


def _add_event(session: Session, clip_id: int, action: str, details: dict | None = None) -> None:
    session.add(ClipEvent(clip_id=clip_id, action=action, details=details))


def connected_accounts(session: Session) -> dict[str, SocialAccount]:
    accounts = session.scalars(select(SocialAccount)).all()
    return {account.platform: account for account in accounts}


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


def queue_publication(session: Session, clip_id: int, platform: str) -> Publication:
    """Явное подтверждение публикации: создаёт/сбрасывает запись и ставит в очередь."""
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
    values = get_all_settings(session)
    if not values.get(_PLATFORM_SETTING[platform], False):
        raise PublicationError(
            f"Публикация в {PLATFORM_NAMES[platform]} отключена. Включите её в «⚙️ Настройки»."
        )
    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == platform))
    if account is None or account.connection_status != "connected":
        raise PublicationError(
            f"Аккаунт {PLATFORM_NAMES[platform]} не подключён. Подключите его в разделе «📤 Публикации»."
        )

    publication = session.scalar(
        select(Publication).where(
            Publication.clip_id == clip_id, Publication.platform == platform
        )
    )
    if publication is not None:
        if publication.status == "published":
            raise PublicationError(
                f"Нарезка уже опубликована в {PLATFORM_NAMES[platform]} — повторная публикация не нужна."
            )
        if publication.status == "publishing":
            raise PublicationError(f"Публикация в {PLATFORM_NAMES[platform]} уже выполняется.")
        if publication.status == "pending":
            raise PublicationError(
                f"Публикация в {PLATFORM_NAMES[platform]} уже подтверждена и ожидает выполнения."
            )
        # failed → явная повторная попытка
        publication.status = "pending"
        publication.error_message = None
        publication.external_post_id = None
        publication.external_url = None
        publication.published_at = None
        _add_event(
            session,
            clip_id,
            "publication_retry_confirmed",
            {"platform": platform, "publication_id": publication.id},
        )
    else:
        publication = Publication(clip_id=clip_id, platform=platform, status="pending")
        session.add(publication)
        session.flush()
        _add_event(
            session,
            clip_id,
            "publication_confirmed",
            {"platform": platform, "publication_id": publication.id},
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
    accounts = connected_accounts(session)
    publications = {
        item.platform: item
        for item in session.scalars(select(Publication).where(Publication.clip_id == clip_id)).all()
    }
    tiktok = publications.get("tiktok")
    instagram = publications.get("instagram")
    return ApprovedClipPublicationView(
        clip_id=clip.id,
        streamer_name=streamer.username,
        score=moment.score,
        clip_status=clip.status,
        duration=clip.duration,
        tiktok_status=tiktok.status if tiktok else None,
        instagram_status=instagram.status if instagram else None,
        tiktok_error=tiktok.error_message if tiktok else None,
        instagram_error=instagram.error_message if instagram else None,
        tiktok_enabled=bool(values["tiktok_publishing_enabled"]),
        instagram_enabled=bool(values["instagram_publishing_enabled"]),
        tiktok_connected=bool(
            accounts.get("tiktok") and accounts["tiktok"].connection_status == "connected"
        ),
        instagram_connected=bool(
            accounts.get("instagram") and accounts["instagram"].connection_status == "connected"
        ),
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
        {"platform": publication.platform, "publication_id": publication.id},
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
        {"platform": publication.platform, "error": publication.error_message},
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
        if publication_id is None:
            break
        processed += 1
        platform_name = PLATFORM_NAMES.get(platform, platform)
        try:
            outcome = await publish_publication(ctx, publication_id)
        except PublishingAuthError as exc:
            message = str(exc)
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            logger.warning("Publication %s auth error: %s", publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}\n"
                "Исправьте причину и подтвердите повторную попытку в разделе «📤 Публикации».",
            )
        except PublishingError as exc:
            message = str(exc)
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            logger.warning("Publication %s failed: %s", publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}\n"
                "Исправьте причину и подтвердите повторную попытку в разделе «📤 Публикации».",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected publication error for publication_id=%s", publication_id)
            message = f"Внутренняя ошибка публикации: {type(exc).__name__}"
            with ctx.session() as session:
                mark_publication_failed(session, publication_id, message)
            await _safe_notify(
                notifier,
                f"⚠️ Не удалось опубликовать нарезку #{clip_id} в {platform_name}: {message}",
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
            await _safe_notify(
                notifier,
                f"✅ {platform_name} подтвердил публикацию нарезки #{clip_id}.\n"
                f"ID публикации: {outcome.external_post_id}{link_line}",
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
