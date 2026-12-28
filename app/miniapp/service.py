"""Данные и действия Telegram Mini App Stream Clipper.

Мини-приложение только управляет системой: показывает реальные данные из БД
(статистика, нарезки, стримеры, публикации, настройки) и по кнопке просит бота
отправить готовое видео в личный чат владельца. Файлы видео и ссылки на них
в ответы API не попадают.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bot import texts
from app.context import AppContext
from app.models import Clip, ClipEvent, ClipMetadata, Moment, Stream, Streamer
from app.services import clip_service, content_service, settings_service, stats_service, system_service
from app.services.storage import storage_path
from app.services.streamer_service import get_streamer, set_tracking_enabled
from app.utils.defaults import SETTING_SPECS

logger = logging.getLogger(__name__)

# Статусы, в которых у нарезки уже есть готовый файл для отправки в чат
VIDEO_STATUSES: tuple[str, ...] = (
    "ready_for_review",
    "approved",
    "saved_without_publishing",
    "ready_to_publish",
    "publishing",
    "publishing_failed",
    "published",
)
REVIEW_STATUSES: tuple[str, ...] = ("ready_for_review", "awaiting_approval")
REJECTABLE_STATUSES: tuple[str, ...] = (*REVIEW_STATUSES, "approved")
CHAT_SENT_ACTIONS: tuple[str, ...] = ("miniapp_video_sent", "review_requested")

VideoSender = Callable[[Path, str], Awaitable[None]]

_STATUS_TONES: dict[str, str] = {
    "ready_for_review": "info",
    "awaiting_approval": "info",
    "pending_render": "warn",
    "rendering": "warn",
    "processing": "warn",
    "analyzing": "warn",
    "publishing": "warn",
    "pending": "warn",
    "approved": "ok",
    "ready_to_publish": "ok",
    "published": "ok",
    "saved_without_publishing": "ok",
    "publishing_failed": "bad",
    "failed": "bad",
    "rejected": "bad",
}

_PLATFORM_ORDER: tuple[str, ...] = ("tiktok", "instagram", "youtube")


class MiniAppActionError(Exception):
    """Ошибка действия мини-приложения с русским текстом и HTTP-статусом."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# Форматирование
# ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _short_dt(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%d.%m, %H:%M UTC")


def _tone(status: str) -> str:
    return _STATUS_TONES.get(status, "neutral")


# ---------------------------------------------------------------------------
# Сборка состояния для интерфейса
# ---------------------------------------------------------------------------


def _clip_rows(
    session: Session,
    *,
    statuses: tuple[str, ...] | None = None,
    limit: int = 30,
) -> list[Any]:
    stmt = (
        select(Clip, Moment, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
    )
    if statuses:
        stmt = stmt.where(Clip.status.in_(statuses))
    stmt = stmt.order_by(Clip.created_at.desc(), Clip.id.desc()).limit(limit)
    return list(session.execute(stmt).all())


def _last_chat_sent(session: Session, clip_ids: list[int]) -> dict[int, datetime]:
    if not clip_ids:
        return {}
    rows = session.execute(
        select(ClipEvent.clip_id, ClipEvent.created_at)
        .where(
            ClipEvent.action.in_(CHAT_SENT_ACTIONS),
            ClipEvent.clip_id.in_(clip_ids),
        )
        .order_by(ClipEvent.created_at.asc(), ClipEvent.id.asc())
    ).all()
    sent: dict[int, datetime] = {}
    for clip_id, created_at in rows:
        if clip_id is not None and created_at is not None:
            sent[int(clip_id)] = created_at
    return sent


def _video_file_exists(ctx: AppContext, file_path: str | None) -> bool:
    if not file_path:
        return False
    try:
        path = storage_path(ctx.settings, file_path)
    except Exception:  # noqa: BLE001 — некорректный путь из БД не должен ломать экран
        return False
    return path.is_file()


def _clip_payload(
    ctx: AppContext,
    clip: Clip,
    moment: Moment,
    streamer: Streamer,
    meta: ClipMetadata | None,
    sent_at: datetime | None,
) -> dict[str, Any]:
    has_video = _video_file_exists(ctx, clip.file_path)
    category = moment.category or ""
    tags = []
    if meta is not None:
        for tag in meta.hashtags or []:
            cleaned = str(tag).strip()
            if cleaned:
                tags.append(cleaned if cleaned.startswith("#") else f"#{cleaned}")
    return {
        "id": clip.id,
        "streamer_name": streamer.username,
        "score": int(moment.score or 0),
        "category": category,
        "category_label": texts.CATEGORY_LABELS.get(category, category),
        "status": clip.status,
        "status_label": texts.STREAM_STATUS_LABELS.get(clip.status, clip.status),
        "status_tone": _tone(clip.status),
        "duration": clip.duration,
        "duration_label": texts.format_duration(clip.duration),
        "created_at": _iso(clip.created_at),
        "created_at_label": _short_dt(clip.created_at),
        "explanation": moment.explanation or "",
        "description": (meta.description if meta is not None else None) or "",
        "hashtags": tags,
        "has_video": has_video,
        "can_send_video": bool(has_video and clip.status in VIDEO_STATUSES),
        "can_approve": clip.status in REVIEW_STATUSES,
        "can_reject": clip.status in REJECTABLE_STATUSES,
        "can_retry": clip.status == "failed",
        "is_pending": clip.status in REVIEW_STATUSES,
        "error_message": clip.error_message or "",
        "last_sent_to_chat_at": _iso(sent_at),
        "last_sent_to_chat_label": _short_dt(sent_at),
    }


def _streamer_payload(streamer: content_service.StreamerView) -> dict[str, Any]:
    permission = streamer.permission_status
    tone = "ok" if permission == "verified" else ("bad" if permission == "rejected" else "warn")
    has_permission = bool(
        permission == "verified"
        and streamer.editing_allowed
        and streamer.redistribution_allowed
        and (streamer.permission_source or "").strip()
        and streamer.permission_verified_at is not None
    )
    return {
        "id": streamer.id,
        "username": streamer.username,
        "channel_url": streamer.channel_url,
        "language": streamer.language or "",
        "tracking_enabled": bool(streamer.tracking_enabled),
        "permission_status": permission,
        "permission_label": texts.PERMISSION_STATUS_LABELS.get(permission, permission),
        "permission_tone": tone,
        "permission_source": streamer.permission_source or "",
        "permission_verified_at_label": _short_dt(streamer.permission_verified_at),
        "editing_allowed": bool(streamer.editing_allowed),
        "redistribution_allowed": bool(streamer.redistribution_allowed),
        "has_processing_permission": has_permission,
        "created_at_label": _short_dt(streamer.created_at),
    }


def _external_url(value: str | None) -> str | None:
    if value and value.startswith(("http://", "https://")):
        return value
    return None


def _publication_payload(item: content_service.PublicationView) -> dict[str, Any]:
    platform = item.platform
    return {
        "clip_id": item.clip_id,
        "platform": platform,
        "platform_label": texts.PLATFORM_LABELS.get(platform, platform),
        "status": item.status,
        "status_label": texts.PUBLICATION_STATUS_LABELS.get(item.status, item.status),
        "status_tone": _tone(item.status),
        "account_name": item.account_name or "",
        "error_message": item.error_message or "",
        "published_at_label": _short_dt(item.published_at),
        "created_at_label": _short_dt(item.created_at),
        "external_url": _external_url(item.external_url),
    }


def build_state(ctx: AppContext) -> dict[str, Any]:
    """Собирает полное состояние для Mini App из реальных данных БД."""
    with ctx.session() as session:
        system_state = system_service.get_state(session)
        stats = stats_service.get_stats(session)

        pending_rows = _clip_rows(session, statuses=REVIEW_STATUSES, limit=20)
        recent_rows = _clip_rows(session, limit=30)
        rows: list[Any] = []
        seen: set[int] = set()
        for row in [*pending_rows, *recent_rows]:
            clip_id = row[0].id
            if clip_id in seen:
                continue
            seen.add(clip_id)
            rows.append(row)

        clip_ids = [row[0].id for row in rows]
        meta_map: dict[int, ClipMetadata] = {}
        if clip_ids:
            for meta in session.scalars(
                select(ClipMetadata).where(ClipMetadata.clip_id.in_(clip_ids))
            ).all():
                meta_map[meta.clip_id] = meta
        sent_map = _last_chat_sent(session, clip_ids)
        clips = [
            _clip_payload(ctx, clip, moment, streamer, meta_map.get(clip.id), sent_map.get(clip.id))
            for clip, moment, streamer in rows
        ]

        streamers = [_streamer_payload(item) for item in content_service.list_streamers(session, limit=100)]
        failed_count = len(content_service.list_failed_clips(session, limit=50))
        accounts_grouped = content_service.list_social_accounts(session)
        accounts: list[dict[str, Any]] = []
        for platform in _PLATFORM_ORDER:
            for account in accounts_grouped.get(platform, []):
                accounts.append(
                    {
                        "id": account.id,
                        "platform": account.platform,
                        "platform_label": texts.PLATFORM_LABELS.get(account.platform, account.platform),
                        "account_name": account.account_name or "—",
                        "connection_status": account.connection_status,
                        "connection_label": texts.ACCOUNT_STATUS_LABELS.get(
                            account.connection_status, account.connection_status
                        ),
                        "is_active": bool(account.is_active),
                    }
                )
        publications = [
            _publication_payload(item)
            for item in content_service.list_recent_publications(session, limit=20)
        ]
        settings_values = settings_service.get_all_settings(session)
        settings_items = [
            {
                "key": key,
                "label": texts.settings_button_label(key, settings_values.get(key, spec.default)),
            }
            for key, spec in SETTING_SPECS.items()
        ]

    avg_processing = stats.avg_processing_seconds
    return {
        "generated_at": _iso(datetime.now(timezone.utc)),
        "system": {
            "is_running": bool(system_state.is_running),
            "paused_at_label": _short_dt(system_state.paused_at),
            "updated_at_label": _short_dt(system_state.updated_at),
            "public_url_configured": bool(ctx.settings.mini_app_url),
        },
        "stats": {
            "streamers_total": stats.streamers_total,
            "streams_total": stats.streams_total,
            "moments_total": stats.moments_total,
            "clips_total": stats.clips_total,
            "clips_pending_review": stats.clips_pending_review,
            "clips_approved": stats.clips_approved,
            "clips_rejected": stats.clips_rejected,
            "clips_failed": failed_count,
            "publications_published": stats.publications_published,
            "publications_failed": stats.publications_failed,
            "avg_processing_seconds": avg_processing,
            "avg_processing_label": (
                texts.format_duration(avg_processing) if avg_processing is not None else "—"
            ),
        },
        "clips": clips,
        "streamers": streamers,
        "accounts": accounts,
        "publications": publications,
        "connections": [
            {"key": "twitch", "label": "Twitch", "configured": ctx.settings.twitch_configured},
            {"key": "tiktok", "label": "TikTok", "configured": ctx.settings.tiktok_configured},
            {"key": "instagram", "label": "Instagram", "configured": ctx.settings.instagram_configured},
            {"key": "youtube", "label": "YouTube Shorts", "configured": ctx.settings.youtube_configured},
        ],
        "settings": settings_items,
    }


# ---------------------------------------------------------------------------
# Действия владельца
# ---------------------------------------------------------------------------


def _parse_clip_id(clip_id: object) -> int:
    try:
        value = int(clip_id)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise MiniAppActionError("Некорректный идентификатор нарезки.") from exc
    if value <= 0:
        raise MiniAppActionError("Некорректный идентификатор нарезки.")
    return value


async def send_clip_video_to_chat(
    ctx: AppContext,
    clip_id: int,
    sender: VideoSender | None,
) -> dict[str, Any]:
    """Отправляет готовое видео нарезки ботом в личный чат владельца."""
    clip_id = _parse_clip_id(clip_id)
    if sender is None:
        raise MiniAppActionError(
            "Отправка видео в чат сейчас недоступна: сервер запущен без подключения к боту.",
            status=503,
        )
    with ctx.session() as session:
        detail = clip_service.load_clip_detail(session, clip_id)
        if detail is None:
            raise MiniAppActionError("Нарезка не найдена.", status=404)
        if detail.status not in VIDEO_STATUSES or not detail.file_path:
            raise MiniAppActionError(
                "Видео для этой нарезки ещё не готово. Дождитесь окончания сборки.",
                status=409,
            )
        try:
            path = storage_path(ctx.settings, detail.file_path)
        except Exception as exc:  # noqa: BLE001
            raise MiniAppActionError(
                "Файл видео не найден в хранилище. Возможно, он был удалён.",
                status=409,
            ) from exc
        if not path.is_file():
            raise MiniAppActionError(
                "Файл видео не найден в хранилище. Возможно, он был удалён.",
                status=409,
            )
        caption = texts.clip_video_caption(detail)

    try:
        await sender(path, caption)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Mini App: не удалось отправить видео нарезки #%s в чат", clip_id)
        raise MiniAppActionError(
            "Не удалось отправить видео в чат с ботом. Попробуйте ещё раз чуть позже.",
            status=502,
        ) from exc

    with ctx.session() as session:
        clip_service.add_event(session, clip_id, "miniapp_video_sent")
    logger.info("Mini App: video of clip #%s sent to owner chat", clip_id)
    return {"message": f"🎬 Видео нарезки #{clip_id} отправлено в чат с ботом."}


def approve_clip(ctx: AppContext, clip_id: int) -> dict[str, Any]:
    clip_id = _parse_clip_id(clip_id)
    with ctx.session() as session:
        try:
            clip_service.approve_clip(session, clip_id)
        except clip_service.ClipError as exc:
            raise MiniAppActionError(str(exc), status=409) from exc
    logger.info("Mini App: clip %s approved", clip_id)
    return {
        "message": (
            f"✅ Нарезка #{clip_id} одобрена. Публикация выполняется только после отдельного "
            "подтверждения в разделе «Публикации»."
        )
    }


def reject_clip(ctx: AppContext, clip_id: int) -> dict[str, Any]:
    clip_id = _parse_clip_id(clip_id)
    with ctx.session() as session:
        try:
            clip_service.reject_clip(session, clip_id)
        except clip_service.ClipError as exc:
            raise MiniAppActionError(str(exc), status=409) from exc
    logger.info("Mini App: clip %s rejected", clip_id)
    return {"message": f"❌ Нарезка #{clip_id} отклонена."}


def retry_clip(ctx: AppContext, clip_id: int) -> dict[str, Any]:
    clip_id = _parse_clip_id(clip_id)
    with ctx.session() as session:
        try:
            clip_service.retry_clip(session, clip_id)
        except clip_service.ClipError as exc:
            raise MiniAppActionError(str(exc), status=409) from exc
    logger.info("Mini App: render retry requested for clip %s", clip_id)
    return {"message": f"🔁 Сборка нарезки #{clip_id} поставлена в очередь."}


def set_system_running(ctx: AppContext, running: bool) -> dict[str, Any]:
    with ctx.session() as session:
        system_service.set_running(session, bool(running))
    if running:
        logger.info("Mini App: owner resumed the system")
        return {"message": "▶️ Обработка запущена."}
    logger.info("Mini App: owner paused the system")
    return {"message": "⏸ Система поставлена на паузу. Новые задачи не берутся в работу."}


def set_streamer_tracking(ctx: AppContext, streamer_id: object, enabled: bool) -> dict[str, Any]:
    try:
        value = int(streamer_id)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise MiniAppActionError("Некорректный идентификатор стримера.") from exc
    if value <= 0:
        raise MiniAppActionError("Некорректный идентификатор стримера.")
    with ctx.session() as session:
        streamer = get_streamer(session, value)
        if streamer is None:
            raise MiniAppActionError("Стример не найден.", status=404)
        set_tracking_enabled(session, streamer, bool(enabled))
        username = streamer.username
    logger.info("Mini App: streamer %s tracking=%s", username, bool(enabled))
    state_label = "включено" if enabled else "выключено"
    return {"message": f"📡 Отслеживание @{username} {state_label}."}
