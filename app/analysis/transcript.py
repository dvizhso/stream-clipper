"""Транскрибация речи локальной моделью faster-whisper (опционально).

Если библиотека не установлена или провайдер отключён, анализ продолжает
работать по звуковым признакам, а субтитры не создаются. Платные внешние
сервисы по умолчанию не используются.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.utils.config import Settings

logger = logging.getLogger(__name__)

_MODEL_CACHE: dict[tuple[str, str, str], object] = {}
_MODEL_LOCK = threading.Lock()


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str
    words: tuple[Word, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Transcript:
    language: str | None
    segments: tuple[Segment, ...]
    provider: str = "local"

    @property
    def text(self) -> str:
        return " ".join(seg.text.strip() for seg in self.segments if seg.text.strip())


def transcribe_video(video_path: Path, settings: Settings) -> Transcript | None:
    """Локальная транскрибация. Возвращает None, если распознавание недоступно."""
    if settings.speech_provider == "none":
        return None

    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except Exception:
        logger.info(
            "faster-whisper не установлен: анализ идёт без распознавания речи и субтитров. "
            "Установите requirements-speech.txt для локальных субтитров."
        )
        return None

    cache_key = (settings.whisper_model, settings.whisper_device, settings.whisper_compute_type)
    try:
        with _MODEL_LOCK:
            model = _MODEL_CACHE.get(cache_key)
            if model is None:
                logger.info(
                    "Loading local Whisper model %s (%s/%s)",
                    settings.whisper_model,
                    settings.whisper_device,
                    settings.whisper_compute_type,
                )
                model = WhisperModel(
                    settings.whisper_model,
                    device=settings.whisper_device,
                    compute_type=settings.whisper_compute_type,
                )
                _MODEL_CACHE[cache_key] = model
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось загрузить локальную модель распознавания: %s", exc)
        return None

    language = settings.whisper_language or None

    try:
        raw_segments, info = model.transcribe(  # type: ignore[attr-defined]
            str(video_path),
            language=language,
            vad_filter=True,
            word_timestamps=True,
            beam_size=5,
        )
        segments: list[Segment] = []
        for item in raw_segments:
            words: list[Word] = []
            for word in getattr(item, "words", None) or []:
                word_text = (getattr(word, "word", "") or "").strip()
                if not word_text:
                    continue
                words.append(
                    Word(
                        start=max(0.0, float(getattr(word, "start", 0.0) or 0.0)),
                        end=max(0.0, float(getattr(word, "end", 0.0) or 0.0)),
                        text=word_text,
                    )
                )
            text = (getattr(item, "text", "") or "").strip()
            if not text and not words:
                continue
            segments.append(
                Segment(
                    start=max(0.0, float(getattr(item, "start", 0.0) or 0.0)),
                    end=max(0.0, float(getattr(item, "end", 0.0) or 0.0)),
                    text=text,
                    words=tuple(words),
                )
            )
        detected = getattr(info, "language", None)
        return Transcript(language=detected, segments=tuple(segments), provider="local")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ошибка локальной транскрибации: %s", exc)
        return None


def segments_text(segments: list[Segment] | tuple[Segment, ...], start: float, end: float) -> str:
    """Текст сегментов, пересекающихся с интервалом."""
    parts = [
        seg.text.strip()
        for seg in segments
        if seg.text.strip() and seg.end > start and seg.start < end
    ]
    return " ".join(parts).strip()


def serialize_segments(segments: tuple[Segment, ...] | list[Segment]) -> list[dict]:
    """Сохраняет тайминговую расшифровку в JSON-поле момента."""
    return [
        {
            "start": round(seg.start, 3),
            "end": round(seg.end, 3),
            "text": seg.text,
            "words": [
                {"start": round(word.start, 3), "end": round(word.end, 3), "text": word.text}
                for word in seg.words
            ],
        }
        for seg in segments
    ]


def deserialize_segments(raw: list[dict] | None) -> list[Segment]:
    """Восстанавливает сегменты из JSON-поля для повторного рендера субтитров."""
    segments: list[Segment] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        words = tuple(
            Word(
                start=float(word.get("start", 0.0)),
                end=float(word.get("end", 0.0)),
                text=str(word.get("text", "")),
            )
            for word in (item.get("words") or [])
            if isinstance(word, dict)
        )
        segments.append(
            Segment(
                start=float(item.get("start", 0.0)),
                end=float(item.get("end", 0.0)),
                text=str(item.get("text", "")),
                words=words,
            )
        )
    return segments
