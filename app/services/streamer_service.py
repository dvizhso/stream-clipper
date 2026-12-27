"""Управление стримерами и подтверждением прав на использование контента."""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PermissionStatus, Streamer
from app.models.base import utcnow

_USERNAME_RE = re.compile(r"^[a-z0-9_]{3,25}$")


class StreamerError(ValueError):
    """Ошибка бизнес-правил при работе со стримером (текст — для пользователя)."""


def normalize_username(raw: str) -> str:
    """Принимает «name», «@name» или ссылку twitch.tv/name и возвращает username."""
    value = (raw or "").strip()
    if not value:
        raise StreamerError("Укажите имя канала Twitch, например: streamer_name")

    lowered = value.lower()
    for prefix in ("https://", "http://"):
        if lowered.startswith(prefix):
            lowered = lowered[len(prefix):]
            break
    for host in ("www.twitch.tv/", "twitch.tv/", "m.twitch.tv/"):
        if lowered.startswith(host):
            lowered = lowered[len(host):]
            break
    lowered = lowered.strip("/").split("?")[0].split("#")[0]
    if "/" in lowered:
        lowered = lowered.split("/")[0]
    if lowered.startswith("@"):
        lowered = lowered[1:]
    lowered = lowered.strip().lower()

    if not _USERNAME_RE.match(lowered):
        raise StreamerError(
            "Некорректное имя канала. Допустимы латинские буквы, цифры и «_», "
            "длина от 3 до 25 символов."
        )
    return lowered


def get_streamer(session: Session, streamer_id: int) -> Streamer | None:
    return session.get(Streamer, streamer_id)


def get_streamer_by_username(session: Session, username: str) -> Streamer | None:
    return session.scalar(select(Streamer).where(Streamer.username == username))


def create_streamer(
    session: Session,
    username: str,
    *,
    twitch_id: str | None = None,
    language: str | None = None,
) -> Streamer:
    username = normalize_username(username)
    if get_streamer_by_username(session, username) is not None:
        raise StreamerError(f"Стример {username} уже добавлен.")
    if twitch_id:
        existing = session.scalar(select(Streamer).where(Streamer.twitch_id == twitch_id))
        if existing is not None:
            raise StreamerError(f"Канал уже добавлен как {existing.username}.")

    streamer = Streamer(
        twitch_id=twitch_id,
        username=username,
        channel_url=f"https://www.twitch.tv/{username}",
        language=language,
        tracking_enabled=True,
        permission_status=PermissionStatus.UNKNOWN.value,
        editing_allowed=False,
        redistribution_allowed=False,
    )
    session.add(streamer)
    session.flush()
    return streamer


def has_processing_permission(streamer: Streamer | None) -> bool:
    """Материал можно обрабатывать только при подтверждённых правах."""
    if streamer is None:
        return False
    return bool(
        streamer.permission_status == PermissionStatus.VERIFIED.value
        and streamer.editing_allowed
        and streamer.redistribution_allowed
        and (streamer.permission_source or "").strip()
        and streamer.permission_verified_at is not None
    )


def set_permission_source(session: Session, streamer: Streamer, source: str) -> None:
    value = " ".join((source or "").split())
    if not value:
        raise StreamerError("Источник права не может быть пустым.")
    if len(value) > 255:
        raise StreamerError("Источник права слишком длинный (максимум 255 символов).")
    streamer.permission_source = value
    if streamer.permission_status == PermissionStatus.VERIFIED.value:
        # Изменение основания требует повторного подтверждения
        streamer.permission_status = PermissionStatus.PENDING.value
        streamer.permission_verified_at = None
    elif streamer.permission_status == PermissionStatus.UNKNOWN.value:
        streamer.permission_status = PermissionStatus.PENDING.value
    session.flush()


def set_permission_notes(session: Session, streamer: Streamer, notes: str) -> None:
    value = (notes or "").strip()
    if len(value) > 2000:
        raise StreamerError("Заметки слишком длинные (максимум 2000 символов).")
    streamer.permission_notes = value or None
    session.flush()


def toggle_editing_allowed(session: Session, streamer: Streamer) -> bool:
    streamer.editing_allowed = not streamer.editing_allowed
    if not streamer.editing_allowed and streamer.permission_status == PermissionStatus.VERIFIED.value:
        streamer.permission_status = PermissionStatus.PENDING.value
        streamer.permission_verified_at = None
    _mark_pending_if_unknown(streamer)
    session.flush()
    return streamer.editing_allowed


def toggle_redistribution_allowed(session: Session, streamer: Streamer) -> bool:
    streamer.redistribution_allowed = not streamer.redistribution_allowed
    if (
        not streamer.redistribution_allowed
        and streamer.permission_status == PermissionStatus.VERIFIED.value
    ):
        streamer.permission_status = PermissionStatus.PENDING.value
        streamer.permission_verified_at = None
    _mark_pending_if_unknown(streamer)
    session.flush()
    return streamer.redistribution_allowed


def _mark_pending_if_unknown(streamer: Streamer) -> None:
    if streamer.permission_status == PermissionStatus.UNKNOWN.value:
        streamer.permission_status = PermissionStatus.PENDING.value


def verify_permission(session: Session, streamer: Streamer) -> None:
    """Подтверждает право только при заполненном источнике и обоих разрешениях."""
    if not (streamer.permission_source or "").strip():
        raise StreamerError(
            "Сначала укажите источник права (кто и чем подтвердил разрешение)."
        )
    if not streamer.editing_allowed:
        raise StreamerError("Отметьте, что монтаж (обработка) контента разрешён.")
    if not streamer.redistribution_allowed:
        raise StreamerError("Отметьте, что распространение (публикация) контента разрешено.")
    streamer.permission_status = PermissionStatus.VERIFIED.value
    streamer.permission_verified_at = utcnow()
    session.flush()


def reject_permission(session: Session, streamer: Streamer) -> None:
    streamer.permission_status = PermissionStatus.REJECTED.value
    streamer.permission_verified_at = None
    streamer.editing_allowed = False
    streamer.redistribution_allowed = False
    session.flush()


def set_tracking_enabled(session: Session, streamer: Streamer, enabled: bool) -> None:
    streamer.tracking_enabled = bool(enabled)
    session.flush()


def update_twitch_language(session: Session, streamer: Streamer, language: str | None) -> None:
    if language and language != streamer.language:
        streamer.language = language[:8]
        session.flush()


def _streams_of(streamer_id: int):
    from app.models import Stream

    return select(Stream.id).where(Stream.streamer_id == streamer_id)


def _clips_of(streamer_id: int):
    from app.models import Clip, Moment

    return (
        select(Clip.id)
        .join(Moment, Moment.id == Clip.moment_id)
        .where(Moment.stream_id.in_(_streams_of(streamer_id)))
    )


def _has_active_jobs(session: Session, streamer: Streamer) -> bool:
    """Есть ли по стримеру задачи, которые сейчас выполняются."""
    from app.models import Clip, Publication, Stream

    if session.scalar(
        select(Stream.id)
        .where(Stream.streamer_id == streamer.id, Stream.status == "analyzing")
        .limit(1)
    ):
        return True
    if session.scalar(
        select(Clip.id)
        .where(Clip.id.in_(_clips_of(streamer.id)), Clip.status == "rendering")
        .limit(1)
    ):
        return True
    if session.scalar(
        select(Publication.id)
        .where(
            Publication.clip_id.in_(_clips_of(streamer.id)),
            Publication.status == "publishing",
        )
        .limit(1)
    ):
        return True
    return False


def delete_streamer(session: Session, settings, streamer: Streamer) -> None:
    """Удаляет стримера со всеми потоками, нарезками, публикациями и их файлами.

    Удаление запрещено, пока по стримеру идёт анализ, сборка или публикация.
    """
    from app.models import Clip, Stream

    if _has_active_jobs(session, streamer):
        raise StreamerError(
            "По этому стримеру сейчас выполняется анализ, сборка или публикация. "
            "Дождитесь завершения операции и повторите удаление."
        )
    files: list[str] = []
    stream_ids = _streams_of(streamer.id)
    files.extend(
        path
        for path in session.scalars(
            select(Stream.source_path).where(Stream.id.in_(stream_ids))
        ).all()
        if path
    )
    for column in (Clip.file_path, Clip.thumbnail_path):
        files.extend(
            path
            for path in session.scalars(
                select(column).where(Clip.id.in_(_clips_of(streamer.id)))
            ).all()
            if path
        )
    session.delete(streamer)
    session.flush()
    storage_root = getattr(settings, "storage_dir", None)
    if storage_root is None:
        return
    from app.services.storage import storage_path

    for relative in files:
        try:
            path = storage_path(settings, relative)
        except Exception:  # noqa: BLE001
            continue
        try:
            if path.exists() and path.is_file() and storage_root.resolve() in path.resolve().parents:
                path.unlink()
        except OSError:
            pass
