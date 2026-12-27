"""Библиотека баннеров: импорт, проверка формата, настройки показа."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Banner, ClipSettings
from app.models.banner import BANNER_PLACEMENTS, BANNER_TYPES
from app.services.storage import storage_path
from app.utils.config import Settings

logger = logging.getLogger(__name__)

MAX_BANNER_SIZE_BYTES = 50 * 1024 * 1024

BANNER_PLACEMENT_NAMES: dict[str, str] = {
    "top_left": "сверху слева",
    "top_right": "сверху справа",
    "center": "по центру",
    "bottom_left": "снизу слева",
    "bottom_right": "снизу справа",
    "fullscreen": "на весь экран",
}

_EXT_TO_TYPE = {
    ".gif": "gif",
    ".png": "png",
    ".jpg": "jpg",
    ".jpeg": "jpg",
    ".mp4": "mp4",
}


class BannerError(ValueError):
    """Ошибка при работе с баннером (русский текст для пользователя)."""


def detect_type_from_bytes(head: bytes) -> str | None:
    """Определяет реальный формат файла по сигнатуре (не доверяем расширению)."""
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mp4"
    return None


def resolve_banner_type(filename: str | None, mime_type: str | None, head: bytes) -> str:
    detected = detect_type_from_bytes(head)
    ext_type = _EXT_TO_TYPE.get(Path(filename or "").suffix.lower())
    mime = (mime_type or "").lower()
    mime_type_guess = None
    if mime == "image/gif":
        mime_type_guess = "gif"
    elif mime == "image/png":
        mime_type_guess = "png"
    elif mime in ("image/jpeg", "image/jpg"):
        mime_type_guess = "jpg"
    elif mime in ("video/mp4", "application/mp4"):
        mime_type_guess = "mp4"

    if detected is None:
        raise BannerError(
            "Файл не похож на GIF, PNG, JPG или MP4. Баннер не сохранён."
        )
    if ext_type is not None and ext_type != detected:
        raise BannerError(
            f"Расширение файла ({Path(filename or '').suffix}) не совпадает с его содержимым "
            f"({detected.upper()}). Переименуйте файл правильно или загрузите другой."
        )
    if ext_type is None and mime_type_guess is not None and mime_type_guess != detected:
        raise BannerError("Тип файла не совпадает с расширением. Загрузите файл ещё раз.")
    if ext_type is None and detected not in BANNER_TYPES:
        raise BannerError("Этот формат баннера не поддерживается.")
    return detected


def validate_banner_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise BannerError("Название баннера не может быть пустым.")
    if len(cleaned) > 100:
        raise BannerError("Название слишком длинное (максимум 100 символов).")
    return cleaned


def get_banner(session: Session, banner_id: int) -> Banner | None:
    return session.get(Banner, banner_id)


def list_banners(session: Session) -> list[Banner]:
    return list(session.scalars(select(Banner).order_by(Banner.created_at.desc(), Banner.id.desc())).all())


def import_banner_file(
    session: Session,
    settings: Settings,
    temp_file: Path,
    *,
    original_name: str | None,
    mime_type: str | None,
    name: str,
) -> Banner:
    """Проверяет скачанный файл и сохраняет его в storage/banners."""
    banner_name = validate_banner_name(name)
    if not temp_file.exists():
        raise BannerError("Загруженный файл не найден.")
    size = temp_file.stat().st_size
    if size <= 0:
        raise BannerError("Файл пустой.")
    if size > MAX_BANNER_SIZE_BYTES:
        raise BannerError(
            f"Файл слишком большой ({size // (1024 * 1024)} МБ). Максимум — 50 МБ."
        )
    with temp_file.open("rb") as handle:
        head = handle.read(32)
    banner_type = resolve_banner_type(original_name, mime_type, head)

    banners_dir = settings.storage_dir / "banners"
    banners_dir.mkdir(parents=True, exist_ok=True)
    relative = f"banners/{uuid.uuid4().hex}.{banner_type}"
    destination = storage_path(settings, relative)
    shutil.copyfile(temp_file, destination)

    banner = Banner(
        name=banner_name,
        file_path=relative,
        type=banner_type,
        file_size_bytes=size,
        placement="top_right",
        default_enabled=False,
        enabled=True,
    )
    session.add(banner)
    session.flush()
    return banner


def set_default_banner(session: Session, banner: Banner) -> None:
    session.execute(update(Banner).where(Banner.id != banner.id).values(default_enabled=False))
    banner.default_enabled = True
    banner.enabled = True
    session.flush()


def toggle_default_banner(session: Session, banner: Banner) -> bool:
    if banner.default_enabled:
        banner.default_enabled = False
    else:
        set_default_banner(session, banner)
    session.flush()
    return banner.default_enabled


def toggle_banner_enabled(session: Session, banner: Banner) -> bool:
    banner.enabled = not banner.enabled
    if not banner.enabled:
        banner.default_enabled = False
    session.flush()
    return banner.enabled


def cycle_banner_placement(session: Session, banner: Banner) -> str:
    current = banner.placement if banner.placement in BANNER_PLACEMENTS else "top_right"
    next_index = (BANNER_PLACEMENTS.index(current) + 1) % len(BANNER_PLACEMENTS)
    banner.placement = BANNER_PLACEMENTS[next_index]
    session.flush()
    return banner.placement


def get_default_banner(session: Session) -> Banner | None:
    return session.scalar(
        select(Banner)
        .where(Banner.default_enabled.is_(True), Banner.enabled.is_(True))
        .order_by(Banner.id.asc())
        .limit(1)
    )


def delete_banner(session: Session, settings: Settings, banner: Banner) -> None:
    session.execute(
        update(ClipSettings)
        .where(ClipSettings.banner_id == banner.id)
        .values(banner_id=None, banner_duration=None, banner_start_seconds=None)
    )
    relative = banner.file_path
    session.delete(banner)
    session.flush()
    try:
        path = storage_path(settings, relative)
        banners_root = (settings.storage_dir / "banners").resolve()
        if path.exists() and banners_root in path.resolve().parents:
            path.unlink()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось удалить файл баннера: %s", exc)
