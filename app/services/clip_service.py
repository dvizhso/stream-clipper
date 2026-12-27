"""Нарезки: карточка для Telegram, изменения оформления, сборка и решения владельца."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.transcript import deserialize_segments
from app.context import AppContext
from app.models import (
    Banner,
    Clip,
    ClipEvent,
    ClipMetadata,
    ClipSettings,
    Moment,
    Publication,
    Stream,
    Streamer,
)
from app.models.base import utcnow
from app.models.banner import BANNER_PLACEMENTS
from app.rendering import renderer as video_renderer
from app.rendering.ffmpeg import MediaToolError
from app.services.banner_service import get_banner
from app.services.storage import storage_path, to_storage_relative

logger = logging.getLogger(__name__)

CROP_TEMPLATES = ("auto_face", "facecam_top", "facecam_overlay", "blurred_background")
SUBTITLE_STYLES = ("classic_white", "outlined", "keywords", "dynamic")
EDITABLE_STATUSES = ("ready_for_review", "awaiting_approval", "pending_render")
REVIEW_STATUSES = ("ready_for_review", "awaiting_approval")


class ClipError(RuntimeError):
    """Ошибка операции с нарезкой (русский текст для пользователя)."""


@dataclass(frozen=True)
class ClipDetail:
    id: int
    streamer_name: str
    stream_title: str | None
    stream_id: int
    score: int
    category: str | None
    explanation: str | None
    transcript: str | None
    status: str
    score_details: dict | None
    duration: float | None
    source_start: float | None
    source_end: float | None
    error_message: str | None
    file_path: str | None
    thumbnail_path: str | None
    crop_template: str
    subtitle_style: str
    subtitles_enabled: bool
    subtitle_language: str | None
    banner_id: int | None
    banner_name: str | None
    banner_placement: str
    banner_start_seconds: float | None
    banner_duration: float | None
    description: str | None
    alternative_descriptions: tuple[str, ...]
    hashtags: tuple[str, ...]
    metadata_language: str | None
    title: str | None
    has_transcript_segments: bool
    created_at: object | None = None

    @property
    def has_file(self) -> bool:
        return bool(self.file_path)

    @property
    def editable(self) -> bool:
        return self.status in EDITABLE_STATUSES


@dataclass(frozen=True)
class RenderInfo:
    clip_id: int
    file_path: str
    thumbnail_path: str | None
    duration: float
    subtitles_written: bool
    used_layout: str
    face_detected: bool


@dataclass(frozen=True)
class PublicationShort:
    id: int
    platform: str
    status: str
    external_post_id: str | None
    external_url: str | None
    error_message: str | None


def get_clip(session: Session, clip_id: int) -> Clip | None:
    return session.get(Clip, clip_id)


def _clip_row(session: Session, clip_id: int):
    return session.execute(
        select(Clip, Moment, Stream, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
        .where(Clip.id == clip_id)
    ).first()


def _ensure_settings(session: Session, clip: Clip) -> ClipSettings:
    settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip.id))
    if settings_row is None:
        settings_row = ClipSettings(clip_id=clip.id)
        session.add(settings_row)
        session.flush()
    return settings_row


def _ensure_metadata_row(session: Session, clip: Clip) -> ClipMetadata:
    row = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip.id))
    if row is None:
        row = ClipMetadata(clip_id=clip.id, alternative_descriptions=[], hashtags=[])
        session.add(row)
        session.flush()
    return row


def load_clip_detail(session: Session, clip_id: int) -> ClipDetail | None:
    row = _clip_row(session, clip_id)
    if row is None:
        return None
    clip, moment, stream, streamer = row
    settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip.id))
    metadata = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip.id))
    banner = None
    if settings_row is not None and settings_row.banner_id:
        banner = session.get(Banner, settings_row.banner_id)
    return ClipDetail(
        id=clip.id,
        streamer_name=streamer.username,
        stream_title=stream.title,
        stream_id=stream.id,
        score=moment.score,
        category=moment.category,
        explanation=moment.explanation,
        transcript=moment.transcript,
        status=clip.status,
        score_details=moment.score_details,
        duration=clip.duration,
        source_start=clip.source_start if clip.source_start is not None else moment.start_time,
        source_end=clip.source_end if clip.source_end is not None else moment.end_time,
        error_message=clip.error_message,
        file_path=clip.file_path,
        thumbnail_path=clip.thumbnail_path,
        crop_template=settings_row.crop_template if settings_row else "auto_face",
        subtitle_style=settings_row.subtitle_style if settings_row else "classic_white",
        subtitles_enabled=bool(settings_row.subtitles_enabled) if settings_row else False,
        subtitle_language=(settings_row.language if settings_row else None),
        banner_id=settings_row.banner_id if settings_row else None,
        banner_name=banner.name if banner else None,
        banner_placement=(
            settings_row.banner_placement if settings_row and settings_row.banner_placement else "top_right"
        ),
        banner_start_seconds=settings_row.banner_start_seconds if settings_row else None,
        banner_duration=settings_row.banner_duration if settings_row else None,
        description=metadata.description if metadata else None,
        alternative_descriptions=tuple(metadata.alternative_descriptions or []) if metadata else (),
        hashtags=tuple(metadata.hashtags or []) if metadata else (),
        metadata_language=metadata.language if metadata else None,
        title=metadata.title if metadata else None,
        has_transcript_segments=bool(moment.transcript_segments),
        created_at=clip.created_at,
    )


def list_publications_for_clip(session: Session, clip_id: int) -> list[PublicationShort]:
    rows = session.scalars(
        select(Publication).where(Publication.clip_id == clip_id).order_by(Publication.id.asc())
    ).all()
    return [
        PublicationShort(
            id=row.id,
            platform=row.platform,
            status=row.status,
            external_post_id=row.external_post_id,
            external_url=row.external_url,
            error_message=row.error_message,
        )
        for row in rows
    ]


def add_event(session: Session, clip_id: int | None, action: str, details: dict | None = None) -> None:
    session.add(ClipEvent(clip_id=clip_id, action=action, details=details))


# ---------------------------------------------------------------------------
# Сборка видео
# ---------------------------------------------------------------------------


def render_clip_job(ctx: AppContext, clip_id: int) -> RenderInfo:
    """Рендерит клип по текущим настройкам (тяжёлая операция, запускать в потоке)."""
    settings = ctx.settings
    with ctx.session() as session:
        row = _clip_row(session, clip_id)
        if row is None:
            raise ClipError("Нарезка не найдена.")
        clip, moment, stream, _streamer = row
        if not stream.source_path:
            raise ClipError("Исходное видео не найдено — файл источника отсутствует.")
        source_path = storage_path(settings, stream.source_path)
        clip_settings = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip.id))
        start = clip.source_start if clip.source_start is not None else moment.start_time
        end = clip.source_end if clip.source_end is not None else moment.end_time
        segments = deserialize_segments(moment.transcript_segments)
        banner_path: Path | None = None
        banner_type: str | None = None
        banner_placement = "top_right"
        banner_start = 0.0
        banner_duration = 0.0
        if clip_settings is not None and clip_settings.banner_id:
            banner = session.get(Banner, clip_settings.banner_id)
            if banner is not None and banner.enabled:
                try:
                    candidate = storage_path(settings, banner.file_path)
                    if candidate.exists():
                        banner_path = candidate
                        banner_type = banner.type
                except Exception:  # noqa: BLE001
                    banner_path = None
                banner_placement = clip_settings.banner_placement or banner.placement or "top_right"
                banner_start = float(clip_settings.banner_start_seconds or 0.0)
                banner_duration = float(clip_settings.banner_duration or 3.0)
        crop_template = clip_settings.crop_template if clip_settings else "auto_face"
        subtitle_style = clip_settings.subtitle_style if clip_settings else "classic_white"
        subtitles_enabled = bool(clip_settings.subtitles_enabled) if clip_settings else bool(segments)

    if not source_path.exists():
        raise ClipError("Исходное видео не найдено в storage/sources.")

    output_abs = storage_path(settings, f"clips/clip_{clip_id}.mp4")
    try:
        result = video_renderer.render_clip(
            source_path=source_path,
            output_path=output_abs,
            start=float(start),
            end=float(end),
            crop_template=crop_template,
            subtitle_style=subtitle_style,
            subtitles_enabled=subtitles_enabled,
            segments=segments,
            banner_path=banner_path,
            banner_type=banner_type,
            banner_placement=banner_placement,
            banner_start=banner_start,
            banner_duration=banner_duration,
            ffmpeg_binary=settings.ffmpeg_binary,
            ffmpeg_timeout=settings.ffmpeg_timeout_seconds,
            work_root=settings.storage_dir / "temporary",
        )
    except MediaToolError as exc:
        raise ClipError(str(exc)) from exc

    thumbnail = result.output_path.with_suffix(".jpg")
    return RenderInfo(
        clip_id=clip_id,
        file_path=to_storage_relative(settings, result.output_path),
        thumbnail_path=to_storage_relative(settings, thumbnail) if thumbnail.exists() else None,
        duration=result.duration,
        subtitles_written=result.subtitles_written,
        used_layout=result.used_layout,
        face_detected=result.face_detected,
    )


# ---------------------------------------------------------------------------
# Редактирование до одобрения
# ---------------------------------------------------------------------------


def _editable_clip(session: Session, clip_id: int) -> Clip:
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise ClipError("Нарезка не найдена.")
    if clip.status not in EDITABLE_STATUSES:
        raise ClipError(
            "Нарезка уже одобрена, отклонена или опубликована — редактирование недоступно."
        )
    return clip


def _schedule_rebuild(clip: Clip) -> None:
    clip.status = "pending_render"
    clip.error_message = None


def _stream_duration(session: Session, clip: Clip) -> float:
    row = session.execute(
        select(Stream.duration_seconds)
        .join(Moment, Moment.stream_id == Stream.id)
        .where(Moment.id == clip.moment_id)
    ).first()
    if row is not None and row[0]:
        return float(row[0])
    return 0.0


def adjust_start(session: Session, clip_id: int, delta_seconds: float) -> float:
    clip = _editable_clip(session, clip_id)
    current_start = float(clip.source_start or 0.0)
    end = float(clip.source_end or clip.duration or 0.0)
    new_start = round(max(0.0, min(current_start + delta_seconds, end - 3.0)), 1)
    clip.source_start = new_start
    clip.duration = round(end - new_start, 2)
    _schedule_rebuild(clip)
    add_event(session, clip.id, "trim_changed", {"source_start": new_start, "source_end": end})
    session.flush()
    return new_start


def adjust_end(session: Session, clip_id: int, delta_seconds: float) -> float:
    clip = _editable_clip(session, clip_id)
    start = float(clip.source_start or 0.0)
    current_end = float(clip.source_end or clip.duration or start + 3.0)
    stream_duration = _stream_duration(session, clip)
    max_end = stream_duration if stream_duration > 0 else max(current_end + 300.0, current_end)
    max_end = min(max_end, start + 180.0)
    new_end = round(min(max_end, max(start + 3.0, current_end + delta_seconds)), 1)
    clip.source_end = new_end
    clip.duration = round(new_end - start, 2)
    _schedule_rebuild(clip)
    add_event(session, clip.id, "trim_changed", {"source_start": start, "source_end": new_end})
    session.flush()
    return new_end


def cycle_crop_template(session: Session, clip_id: int) -> str:
    clip = _editable_clip(session, clip_id)
    row = _ensure_settings(session, clip)
    current = row.crop_template if row.crop_template in CROP_TEMPLATES else CROP_TEMPLATES[0]
    row.crop_template = CROP_TEMPLATES[(CROP_TEMPLATES.index(current) + 1) % len(CROP_TEMPLATES)]
    _schedule_rebuild(clip)
    add_event(session, clip.id, "crop_changed", {"crop_template": row.crop_template})
    session.flush()
    return row.crop_template


def cycle_subtitle_style(session: Session, clip_id: int) -> str:
    clip = _editable_clip(session, clip_id)
    row = _ensure_settings(session, clip)
    current = row.subtitle_style if row.subtitle_style in SUBTITLE_STYLES else SUBTITLE_STYLES[0]
    row.subtitle_style = SUBTITLE_STYLES[(SUBTITLE_STYLES.index(current) + 1) % len(SUBTITLE_STYLES)]
    _schedule_rebuild(clip)
    add_event(session, clip.id, "subtitle_style_changed", {"subtitle_style": row.subtitle_style})
    session.flush()
    return row.subtitle_style


def toggle_subtitles(session: Session, clip_id: int) -> bool:
    clip = _editable_clip(session, clip_id)
    row = _ensure_settings(session, clip)
    row.subtitles_enabled = not row.subtitles_enabled
    _schedule_rebuild(clip)
    add_event(session, clip.id, "subtitles_toggled", {"enabled": row.subtitles_enabled})
    session.flush()
    return row.subtitles_enabled


def set_banner(session: Session, clip_id: int, banner_id: int | None) -> Banner | None:
    clip = _editable_clip(session, clip_id)
    row = _ensure_settings(session, clip)
    if banner_id is None:
        row.banner_id = None
        row.banner_duration = None
        row.banner_start_seconds = None
        _schedule_rebuild(clip)
        add_event(session, clip.id, "banner_changed", {"banner_id": None})
        session.flush()
        return None
    banner = get_banner(session, banner_id)
    if banner is None:
        raise ClipError("Баннер не найден.")
    if not banner.enabled:
        raise ClipError("Этот баннер отключён — включите его в разделе «🖼 Баннеры».")
    row.banner_id = banner.id
    row.banner_duration = row.banner_duration or 3.0
    row.banner_start_seconds = row.banner_start_seconds if row.banner_start_seconds is not None else 0.0
    row.banner_placement = banner.placement if banner.placement in BANNER_PLACEMENTS else "top_right"
    _schedule_rebuild(clip)
    add_event(session, clip.id, "banner_changed", {"banner_id": banner.id})
    session.flush()
    return banner


def cycle_banner_placement(session: Session, clip_id: int) -> str:
    clip = _editable_clip(session, clip_id)
    row = _ensure_settings(session, clip)
    if row.banner_id is None:
        raise ClipError("Сначала выберите баннер для нарезки.")
    current = row.banner_placement if row.banner_placement in BANNER_PLACEMENTS else "top_right"
    row.banner_placement = BANNER_PLACEMENTS[(BANNER_PLACEMENTS.index(current) + 1) % len(BANNER_PLACEMENTS)]
    _schedule_rebuild(clip)
    add_event(session, clip.id, "banner_placement_changed", {"placement": row.banner_placement})
    session.flush()
    return row.banner_placement


# ---------------------------------------------------------------------------
# Решения владельца
# ---------------------------------------------------------------------------


def retry_clip(session: Session, clip_id: int) -> Clip:
    """Повторная сборка нарезки после ошибки (файл или настройки уже исправлены)."""
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise ClipError("Нарезка не найдена.")
    if clip.status != "failed":
        raise ClipError("Повторить сборку можно только для нарезки, сборка которой завершилась ошибкой.")
    clip.status = "pending_render"
    clip.error_message = None
    add_event(session, clip.id, "render_retry_requested")
    session.flush()
    return clip


def approve_clip(session: Session, clip_id: int) -> Clip:
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise ClipError("Нарезка не найдена.")
    if clip.status not in REVIEW_STATUSES:
        raise ClipError("Эту нарезку уже нельзя одобрить (она уже обработана или ещё собирается).")
    clip.status = "approved"
    add_event(session, clip.id, "approved")
    session.flush()
    return clip


def reject_clip(session: Session, clip_id: int) -> Clip:
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise ClipError("Нарезка не найдена.")
    if clip.status not in (*REVIEW_STATUSES, "approved"):
        raise ClipError("Эту нарезку уже нельзя отклонить.")
    clip.status = "rejected"
    add_event(session, clip.id, "rejected")
    session.flush()
    return clip


def save_without_publishing(session: Session, clip_id: int) -> Clip:
    clip = session.get(Clip, clip_id)
    if clip is None:
        raise ClipError("Нарезка не найдена.")
    if clip.status != "approved":
        raise ClipError("Сначала одобрите нарезку.")
    clip.status = "saved_without_publishing"
    add_event(session, clip.id, "saved_without_publishing")
    session.flush()
    return clip
