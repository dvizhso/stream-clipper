"""Извлечение звука и расчёт громкости по кадрам (без внешних платных сервисов)."""

from __future__ import annotations

import logging
import math
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

from app.rendering.ffmpeg import run_ffmpeg

logger = logging.getLogger(__name__)

ANALYSIS_SAMPLE_RATE = 8000
FRAME_SECONDS = 0.5


@dataclass(frozen=True)
class AudioFrame:
    """Средняя громкость (RMS, дБFS) за отрезок времени."""

    time: float
    rms_db: float


def extract_analysis_audio(video_path: Path, wav_path: Path, ffmpeg_binary: str = "ffmpeg") -> bool:
    """Извлекает моно-дорожку 8 кГц для быстрого анализа громкости.

    Возвращает False, если в видео нет звука (ffmpeg не создал файл).
    """
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    result = run_ffmpeg(
        [
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(ANALYSIS_SAMPLE_RATE),
            "-f",
            "wav",
            str(wav_path),
        ],
        ffmpeg_binary=ffmpeg_binary,
        check=False,
    )
    if not wav_path.exists() or wav_path.stat().st_size <= 44:
        logger.info("No audio track extracted from %s: %s", video_path.name, result.stderr[-300:])
        return False
    return True


def analyze_waveform(wav_path: Path, frame_seconds: float = FRAME_SECONDS) -> list[AudioFrame]:
    """Считает RMS-громкость (дБFS) для каждого полусекундного отрезка."""
    with wave.open(str(wav_path), "rb") as wav:
        channels = wav.getnchannels()
        sample_width = wav.getsampwidth()
        rate = wav.getframerate()
        total_frames = wav.getnframes()

        if sample_width != 2:
            raise ValueError("Ожидается 16-битный WAV")
        if channels != 1:
            raise ValueError("Ожидается моно-WAV")

        frames: list[AudioFrame] = []
        window = max(1, int(rate * frame_seconds))
        max_amplitude = 32768.0
        index = 0
        while index < total_frames:
            raw = wav.readframes(window)
            if not raw:
                break
            samples = array("h")
            samples.frombytes(raw)
            count = len(samples)
            if count == 0:
                break
            mean_square = sum(value * value for value in samples) / count
            rms = math.sqrt(mean_square) / max_amplitude
            rms_db = 20.0 * math.log10(rms) if rms > 1e-9 else -90.0
            frames.append(AudioFrame(time=index / rate + frame_seconds / 2, rms_db=max(-90.0, rms_db)))
            index += window
        return frames
