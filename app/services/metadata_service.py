"""Сервис описаний, заголовков и хэштегов нарезок."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.metadata.captions import GeneratedMetadata, build_caption, generate_metadata, normalize_hashtags
from app.models import Clip, ClipMetadata, ClipSettings, Moment, Stream, Streamer


class MetadataError(ValueError):
    """Ошибка работы с описанием (текст для пользователя)."""


def _context_for_clip(session: Session, clip_id: int) -> tuple[Clip, Moment, Streamer] | None:
    row = session.execute(
        select(Clip, Moment, Streamer)
        .join(Moment, Clip.moment_id == Moment.id)
        .join(Stream, Moment.stream_id == Stream.id)
        .join(Streamer, Stream.streamer_id == Streamer.id)
        .where(Clip.id == clip_id)
    ).first()
    if row is None:
        return None
    clip, moment, streamer = row
    return clip, moment, streamer


def get_metadata(session: Session, clip_id: int) -> ClipMetadata | None:
    return session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip_id))


def _settings_for(session: Session, clip_id: int) -> ClipSettings | None:
    return session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip_id))


def ensure_metadata_for_clip(
    session: Session,
    clip_id: int,
    *,
    auto_description: bool = True,
    auto_hashtags: bool = True,
    force: bool = False,
) -> ClipMetadata | None:
    """Создаёт (или по force перегенерирует) описание и хэштеги для нарезки."""
    context = _context_for_clip(session, clip_id)
    if context is None:
        return None
    clip, moment, streamer = context
    existing = get_metadata(session, clip_id)
    if existing is not None and not force:
        return existing

    generated: GeneratedMetadata = generate_metadata(
        category=moment.category,
        transcript=moment.transcript or "",
        title=None,
        streamer_name=streamer.username,
        auto_description=auto_description,
        auto_hashtags=auto_hashtags,
    )
    if existing is None:
        existing = ClipMetadata(
            clip_id=clip_id,
            description=generated.description or None,
            alternative_descriptions=list(generated.alternative_descriptions),
            hashtags=list(generated.hashtags),
            language=generated.language,
            title=generated.title,
        )
        session.add(existing)
    else:
        existing.description = generated.description or None
        existing.alternative_descriptions = list(generated.alternative_descriptions)
        existing.hashtags = list(generated.hashtags)
        existing.language = generated.language
        existing.title = generated.title
    session.flush()
    return existing


def cycle_description(session: Session, clip_id: int) -> str:
    """Переключает описание на следующий вариант (EN / DE / альтернативный EN)."""
    row = get_metadata(session, clip_id)
    if row is None:
        raise MetadataError("Описание для этой нарезки ещё не создано.")
    variants = [row.description or ""] + list(row.alternative_descriptions or [])
    variants = [item for item in variants if item is not None]
    # Убираем пустые и дубли, сохраняя порядок
    cleaned: list[str] = []
    for item in variants:
        if item.strip() and item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise MetadataError("Нет готовых вариантов описания — введите текст вручную.")
    rotated = cleaned[1:] + cleaned[:1]
    row.description = rotated[0]
    row.alternative_descriptions = rotated[1:]
    session.flush()
    return row.description


def set_description(session: Session, clip_id: int, description: str) -> ClipMetadata:
    text = " ".join((description or "").split())
    if not text:
        raise MetadataError("Описание не может быть пустым.")
    if len(text) > 2000:
        raise MetadataError("Описание слишком длинное (максимум 2000 символов).")
    row = get_metadata(session, clip_id)
    if row is None:
        row = ClipMetadata(clip_id=clip_id, alternative_descriptions=[], hashtags=[])
        session.add(row)
    old = row.description
    if old and old != text:
        alternatives = [item for item in (row.alternative_descriptions or []) if item != old and item != text]
        row.alternative_descriptions = [old] + alternatives
    row.description = text
    row.language = "custom"
    session.flush()
    return row


def set_hashtags(session: Session, clip_id: int, raw: str | list[str]) -> ClipMetadata:
    tags = normalize_hashtags(raw)
    if not tags:
        raise MetadataError("Укажите хотя бы один хэштег, например: twitch funny clips")
    row = get_metadata(session, clip_id)
    if row is None:
        row = ClipMetadata(clip_id=clip_id, alternative_descriptions=[], hashtags=[])
        session.add(row)
    row.hashtags = tags
    session.flush()
    return row


def caption_for_clip(session: Session, clip: Clip, platform: str | None = None) -> str:
    """Итоговая подпись для платформы из текущих описания и хэштегов."""
    row = get_metadata(session, clip.id)
    if row is None:
        return ""
    if platform == "tiktok":
        limit = 150
    elif platform == "youtube":
        limit = 5000
    else:
        limit = 2200
    return build_caption(row.description, list(row.hashtags or []), limit=limit)
