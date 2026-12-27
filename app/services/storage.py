"""Работа с путями внутри папки storage."""

from __future__ import annotations

from pathlib import Path

from app.utils.config import Settings


class UnsafePathError(ValueError):
    """Попытка выйти за пределы разрешённой папки."""


def storage_path(settings: Settings, relative: str | Path) -> Path:
    """Преобразует путь из БД в абсолютный путь.

    Относительные пути считаются от storage_dir. Абсолютные пути допустимы
    только для файлов, созданных самим приложением (например, старые записи).
    """
    candidate = Path(relative)
    if candidate.is_absolute():
        return candidate
    root = settings.storage_dir.resolve()
    resolved = (root / candidate).resolve()
    if resolved != root and root not in resolved.parents:
        raise UnsafePathError(f"Путь выходит за пределы storage: {relative}")
    return resolved


def to_storage_relative(settings: Settings, path: Path) -> str:
    """Возвращает путь относительно storage_dir (в POSIX-виде) или абсолютный путь."""
    resolved = path.resolve()
    root = settings.storage_dir.resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return resolved.as_posix()


def ensure_parent(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
