"""Безопасный запуск FFmpeg/ffprobe: только списком аргументов, без shell."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


class MediaToolError(RuntimeError):
    """Ошибка FFmpeg/ffprobe с понятным пользователю текстом."""


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
    video_codec: str | None = None
    audio_codec: str | None = None


def resolve_binary(binary: str, *, label: str) -> str | None:
    """Находит исполняемый файл по указанному пути или в PATH.

    Если системный FFmpeg не установлен, но установлен необязательный пакет
    imageio-ffmpeg (входит в requirements-dev), используется его бинарник —
    это позволяет запускать обработку видео локально без ручной установки.
    """
    if not binary:
        return None
    candidate = Path(binary)
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(binary)
    if found:
        return found
    if Path(binary).stem.lower() == "ffmpeg":
        try:
            import imageio_ffmpeg  # type: ignore[import-not-found]

            fallback = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:  # noqa: BLE001 - пакет необязателен
            return None
        if fallback and Path(fallback).is_file():
            logger.info("Системный FFmpeg не найден — используется бинарник imageio-ffmpeg: %s", fallback)
            return fallback
    return None


def ensure_ffmpeg(ffmpeg_binary: str = "ffmpeg") -> str:
    resolved = resolve_binary(ffmpeg_binary, label="FFmpeg")
    if resolved is None:
        raise MediaToolError(
            "FFmpeg не найден. Установите FFmpeg (или запустите через Docker) и укажите "
            "путь в переменной FFMPEG_BINARY, если он не в PATH."
        )
    return resolved


def run_ffmpeg(
    args: list[str],
    *,
    ffmpeg_binary: str = "ffmpeg",
    timeout: int | None = None,
    cwd: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Запускает ffmpeg с аргументами-списком и без пользовательской оболочки."""
    binary = ensure_ffmpeg(ffmpeg_binary)
    command = [binary, *args]
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaToolError("FFmpeg не успел обработать видео за отведённое время.") from exc
    except OSError as exc:
        raise MediaToolError(f"Не удалось запустить FFmpeg: {exc}") from exc

    if check and result.returncode != 0:
        tail = " ".join((result.stderr or "").strip().splitlines()[-4:])[-600:]
        logger.error("FFmpeg failed (code %s): %s", result.returncode, tail)
        raise MediaToolError(f"FFmpeg завершился с ошибкой: {tail or 'без описания'}")
    return result


def _parse_ffmpeg_duration(text: str) -> tuple[float, int | None, int | None, bool, bool, str | None, str | None]:
    """Резервный разбор вывода `ffmpeg -i`, если ffprobe недоступен."""
    duration = 0.0
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if match:
        hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
        duration = hours * 3600 + minutes * 60 + seconds
    has_video = bool(re.search(r"Stream #\d+:\d+.*?: Video:", text))
    has_audio = bool(re.search(r"Stream #\d+:\d+.*?: Audio:", text))
    width = height = None
    video_match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    if video_match:
        width, height = int(video_match.group(1)), int(video_match.group(2))
    video_codec = audio_codec = None
    codec_match = re.search(r"Video:\s*([A-Za-z0-9_]+)", text)
    if codec_match:
        video_codec = codec_match.group(1)
    audio_match = re.search(r"Audio:\s*([A-Za-z0-9_]+)", text)
    if audio_match:
        audio_codec = audio_match.group(1)
    return duration, width, height, has_video, has_audio, video_codec, audio_codec


def probe_media(
    path: Path,
    *,
    ffmpeg_binary: str = "ffmpeg",
    ffprobe_binary: str = "ffprobe",
    timeout: int = 60,
) -> MediaInfo:
    """Возвращает длительность, разрешение и наличие дорожек.

    Использует ffprobe; если его нет рядом с FFmpeg, разбирает вывод `ffmpeg -i`.
    """
    if not path.exists():
        raise MediaToolError(f"Файл не найден: {path.name}")

    probe = resolve_binary(ffprobe_binary, label="ffprobe")
    if probe:
        try:
            result = subprocess.run(
                [
                    probe,
                    "-v",
                    "error",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                shell=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                payload = json.loads(result.stdout)
                fmt = payload.get("format") or {}
                streams = payload.get("streams") or []
                video = next((s for s in streams if s.get("codec_type") == "video"), None)
                audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
                duration = 0.0
                for raw in (fmt.get("duration"), (video or {}).get("duration"), (audio or {}).get("duration")):
                    try:
                        if raw is not None and float(raw) > 0:
                            duration = float(raw)
                            break
                    except (TypeError, ValueError):
                        continue
                width = int(video["width"]) if video and video.get("width") else None
                height = int(video["height"]) if video and video.get("height") else None
                return MediaInfo(
                    duration=duration,
                    width=width,
                    height=height,
                    has_video=video is not None,
                    has_audio=audio is not None,
                    video_codec=(video or {}).get("codec_name"),
                    audio_codec=(audio or {}).get("codec_name"),
                )
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError) as exc:
            logger.warning("ffprobe не сработал для %s: %s", path.name, exc)

    # Резервный путь: ffmpeg -i (для него не нужен ffprobe)
    result = run_ffmpeg(["-hide_banner", "-i", str(path)], ffmpeg_binary=ffmpeg_binary, timeout=timeout, check=False)
    text = (result.stderr or "") + (result.stdout or "")
    duration, width, height, has_video, has_audio, vcodec, acodec = _parse_ffmpeg_duration(text)
    if not has_video and not has_audio:
        raise MediaToolError("Не удалось распознать видеофайл: нет видеодорожки.")
    return MediaInfo(
        duration=duration,
        width=width,
        height=height,
        has_video=has_video,
        has_audio=has_audio,
        video_codec=vcodec,
        audio_codec=acodec,
    )
