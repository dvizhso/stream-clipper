"""Приём разрешённых видео: загрузка из Telegram, папка incoming, локальные файлы."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import shutil
import socket
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import aiohttp
from sqlalchemy.orm import Session

from app.context import AppContext
from app.models import Stream, Streamer
from app.services.storage import storage_path, to_storage_relative
from app.services.streamer_service import (
    StreamerError,
    get_streamer,
    get_streamer_by_username,
    has_processing_permission,
    normalize_username,
)

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".flv", ".mpg", ".mpeg"}


class SourceError(ValueError):
    """Ошибка приёма видео (русский текст для пользователя)."""


@dataclass(frozen=True)
class IncomingOutcome:
    filename: str
    ok: bool
    message: str
    stream_id: int | None = None


def _safe_extension(filename: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(ext.lstrip(".") for ext in VIDEO_EXTENSIONS))
        raise SourceError(
            f"Формат «{suffix or 'без расширения'}» не поддерживается. Допустимые: {allowed}."
        )
    return suffix


def _clean_title(title: str | None, fallback: str) -> str:
    cleaned = " ".join((title or "").split()) or Path(fallback).stem or "Видео"
    if len(cleaned) > 200:
        cleaned = cleaned[:199].rstrip() + "…"
    return cleaned


def _ensure_permission(streamer: Streamer | None) -> None:
    if streamer is None:
        raise SourceError("Стример не найден.")
    if not has_processing_permission(streamer):
        raise SourceError(
            f"Для стримера {streamer.username} не подтверждены права на обработку и "
            "распространение контента. Откройте «📡 Мои стримеры» → карточку стримера и "
            "заполните разрешение (источник права, монтаж, распространение)."
        )


def create_stream_from_file(
    session: Session,
    ctx: AppContext,
    streamer: Streamer,
    temp_file: Path,
    *,
    original_name: str | None = None,
    title: str | None = None,
    move: bool = False,
    source_type: str = "upload",
) -> Stream:
    """Помещает проверенный файл в storage/sources и создаёт Stream в очереди анализа."""
    _ensure_permission(streamer)
    if not temp_file.exists():
        raise SourceError("Файл не найден.")
    if temp_file.stat().st_size <= 0:
        raise SourceError("Файл пустой.")
    max_bytes = ctx.settings.max_upload_size_mb * 1024 * 1024
    size = temp_file.stat().st_size
    if size > max_bytes:
        raise SourceError(
            f"Файл больше допустимого размера ({ctx.settings.max_upload_size_mb} МБ)."
        )
    name_for_ext = original_name or temp_file.name
    suffix = _safe_extension(name_for_ext)

    sources_dir = ctx.settings.storage_dir / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    target_name = f"{uuid.uuid4().hex}{suffix}"
    target = storage_path(ctx.settings, f"sources/{target_name}")
    if move:
        shutil.move(str(temp_file), str(target))
    else:
        shutil.copyfile(temp_file, target)

    stream = Stream(
        streamer_id=streamer.id,
        source_id=f"upload:{uuid.uuid4().hex}",
        source_type=source_type if source_type in ("direct", "upload") else "upload",
        title=_clean_title(title, name_for_ext),
        source_url=None,
        source_path=to_storage_relative(ctx.settings, target),
        status="pending_analysis",
    )
    session.add(stream)
    session.flush()
    logger.info("Accepted source file for streamer %s: stream_id=%s, size=%s", streamer.username, stream.id, size)
    return stream


def ingest_file(
    ctx: AppContext,
    streamer_id: int,
    temp_file: Path,
    *,
    original_name: str | None = None,
    title: str | None = None,
    move: bool = False,
) -> int:
    """Принимает файл для стримера (проверяет права) и возвращает id потока."""
    with ctx.session() as session:
        streamer = get_streamer(session, streamer_id)
        stream = create_stream_from_file(
            session, ctx, streamer, temp_file, original_name=original_name, title=title, move=move
        )
        return stream.id


def parse_incoming_filename(filename: str) -> tuple[str | None, str]:
    """Имя вида «streamer__Название.mp4» → (username, title)."""
    stem = Path(filename).stem
    if "__" not in stem:
        return None, stem
    username_part, title_part = stem.split("__", 1)
    title = title_part.replace("_", " ").strip() or stem
    return username_part.strip(), title


def process_incoming_file(ctx: AppContext, path: Path) -> IncomingOutcome:
    """Обрабатывает один файл из storage/incoming; при ошибке переносит в rejected/."""
    rejected_dir = ctx.settings.storage_dir / "incoming" / "rejected"
    try:
        username_raw, title = parse_incoming_filename(path.name)
        if not username_raw:
            raise SourceError(
                "Имя файла должно быть вида «имя_стримера__Название.mp4» (два подчёркивания)."
            )
        try:
            username = normalize_username(username_raw)
        except StreamerError as exc:
            raise SourceError(str(exc)) from exc
        suffix = _safe_extension(path.name)

        with ctx.session() as session:
            streamer = get_streamer_by_username(session, username)
            if streamer is None:
                raise SourceError(f"Стример {username} не найден. Сначала добавьте его в боте.")
            _ensure_permission(streamer)
            stream = create_stream_from_file(
                session,
                ctx,
                streamer,
                path,
                original_name=f"file{suffix}",
                title=title,
                move=True,
            )
            return IncomingOutcome(
                filename=path.name,
                ok=True,
                message=f"Видео «{title}» принято для {username} (поток #{stream.id}).",
                stream_id=stream.id,
            )
    except Exception as exc:  # noqa: BLE001
        message = str(exc) if isinstance(exc, SourceError) else f"Не удалось принять файл: {exc}"
        try:
            rejected_dir.mkdir(parents=True, exist_ok=True)
            if path.exists():
                destination = rejected_dir / path.name
                if destination.exists():
                    destination = rejected_dir / f"{path.stem}_{uuid.uuid4().hex[:6]}{path.suffix}"
                shutil.move(str(path), str(destination))
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось переместить отклонённый файл %s", path.name)
        logger.warning("Incoming file rejected: %s — %s", path.name, message)
        return IncomingOutcome(filename=path.name, ok=False, message=message)


async def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SourceError("Ссылка должна начинаться с http:// или https://.")
    host = parsed.hostname
    try:
        if host == "localhost":
            raise SourceError("Ссылки на локальные адреса запрещены.")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except SourceError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"Не удалось разрешить адрес сайта: {type(exc).__name__}") from exc
    if not infos:
        raise SourceError("Не удалось определить адрес сайта по ссылке.")
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if not address.is_global:
            raise SourceError(
                "Ссылки на локальные и внутренние адреса запрещены. Укажите публичный адрес видео."
            )


async def download_video_from_url(ctx: AppContext, url: str, destination: Path) -> tuple[Path, str]:
    """Скачивает видео по публичной http(s)-ссылке с ограничением размера.

    Возвращает (путь к временному файлу, исходное имя файла).
    """
    current = (url or "").strip()
    if not current:
        raise SourceError("Пустая ссылка.")
    max_bytes = ctx.settings.max_upload_size_mb * 1024 * 1024
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=60)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for _hop in range(4):
                await _validate_public_url(current)
                async with session.get(current, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise SourceError("Сайт вернул пустой редирект.")
                        current = urljoin(current, location)
                        continue
                    if response.status != 200:
                        raise SourceError(
                            f"Не удалось скачать видео по ссылке (HTTP {response.status})."
                        )
                    declared = response.headers.get("Content-Length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise SourceError(
                            f"Файл больше допустимого размера ({ctx.settings.max_upload_size_mb} МБ)."
                        )
                    filename = Path(unquote(urlparse(current).path)).name or "video.mp4"
                    content_type = (
                        response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    )
                    if content_type in ("text/html", "application/xhtml+xml", "application/json", "text/plain"):
                        raise SourceError(
                            "Ссылка ведёт на веб-страницу, а не на видеофайл. Нужна прямая ссылка "
                            "на файл (MP4, MOV, WEBM и т.п.) или загрузка видео в чат/папку incoming."
                        )
                    try:
                        _safe_extension(filename)
                    except SourceError:
                        if content_type.startswith("video/"):
                            filename = f"{Path(filename).stem or 'video'}.mp4"
                        elif content_type in (
                            "application/vnd.apple.mpegurl",
                            "application/x-mpegurl",
                            "audio/mpegurl",
                        ) or filename.lower().endswith(".m3u8"):
                            raise SourceError(
                                "Ссылка ведёт на потоковый плейлист (HLS/m3u8), а не на видеофайл. "
                                "Нужна прямая ссылка на запись (MP4, MOV, WEBM и т.п.)."
                            ) from None
                        else:
                            raise SourceError(
                                "Ссылка ведёт не на видеофайл. Нужна прямая ссылка на MP4, MOV, "
                                "WEBM, MKV и т.п. (страницы Twitch/YouTube не поддерживаются)."
                            ) from None
                    downloaded = 0
                    with destination.open("wb") as handle:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                raise SourceError(
                                    f"Файл больше допустимого размера ({ctx.settings.max_upload_size_mb} МБ)."
                                )
                            handle.write(chunk)
                    if downloaded == 0:
                        raise SourceError("Сайт вернул пустой файл.")
                    return destination, filename
            raise SourceError("Слишком много перенаправлений по ссылке.")
    except SourceError:
        destination.unlink(missing_ok=True)
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        destination.unlink(missing_ok=True)
        raise SourceError(f"Не удалось скачать видео: {type(exc).__name__}") from exc


def scan_incoming(ctx: AppContext) -> list[IncomingOutcome]:
    """Забирает все новые видео из storage/incoming."""
    incoming_dir = ctx.settings.storage_dir / "incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    outcomes: list[IncomingOutcome] = []
    for path in sorted(incoming_dir.iterdir(), key=lambda item: item.name):
        if not path.is_file():
            continue
        if path.name.startswith(".") or path.suffix.lower() == ".part" or path.suffix.lower() == ".tmp":
            continue
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            # Посторонние файлы не трогаем, но и не пытаемся обрабатывать
            continue
        outcomes.append(process_incoming_file(ctx, path))
    return outcomes
