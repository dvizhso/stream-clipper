"""Анализ потока, выбор моментов и постановка нарезок в очередь сборки."""

from __future__ import annotations

import logging
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.audio import analyze_waveform, extract_analysis_audio
from app.analysis.scoring import HighlightChoice, select_highlights
from app.analysis.transcript import (
    Segment,
    deserialize_segments,
    serialize_segments,
    transcribe_video,
)
from app.context import AppContext
from app.models import (
    Clip,
    ClipEvent,
    ClipSettings,
    Moment,
    ProcessedInterval,
    Stream,
    Streamer,
)
from app.models.base import utcnow
from app.rendering.ffmpeg import MediaToolError, probe_media
from app.services.banner_service import get_default_banner
from app.services.metadata_service import ensure_metadata_for_clip
from app.services.settings_service import get_all_settings
from app.services.storage import storage_path
from app.services.streamer_service import has_processing_permission
from app.utils.defaults import SETTING_SPECS


class AnalysisError(RuntimeError):
    """Ошибка анализа с русским текстом для владельца."""


@dataclass(frozen=True)
class AnalysisResult:
    stream_id: int
    streamer_name: str
    ok: bool
    clips_created: int
    best_score: int | None
    message: str
    min_score: int
    speech_used: bool


def analyze_stream(ctx: AppContext, stream_id: int, *, max_clips: int | None = None) -> AnalysisResult:
    """Полный анализ потока: звук, речь, оценка, создание моментов и нарезок."""
    settings = ctx.settings
    workdir = Path(tempfile.mkdtemp(prefix=f"analyze_{stream_id}_", dir=str(settings.storage_dir / "temporary")))
    try:
        # --- Данные из БД (сессия закрывается до тяжёлых операций) ---
        with ctx.session() as session:
            stream = session.get(Stream, stream_id)
            if stream is None:
                raise AnalysisError("Поток не найден в базе данных.")
            streamer = session.get(Streamer, stream.streamer_id)
            if not has_processing_permission(streamer):
                raise AnalysisError(
                    "Нет подтверждённых прав на обработку и распространение контента этого стримера."
                )
            if not stream.source_path:
                raise AnalysisError(
                    "У источника нет локального видеофайла. Загрузите разрешённое видео в боте."
                )
            source_path = storage_path(settings, stream.source_path)
            if not source_path.exists():
                raise AnalysisError("Файл источника не найден в папке storage/sources.")
            values = get_all_settings(session)
            title = stream.title or ""
            streamer_name = streamer.username
            streamer_language = streamer.language
            excluded: list[tuple[float, float]] = [
                (row.start_time, row.end_time)
                for row in session.scalars(
                    select(ProcessedInterval).where(ProcessedInterval.stream_id == stream.id)
                ).all()
            ]
            existing_moments = session.execute(
                select(Moment.start_time, Moment.end_time).where(Moment.stream_id == stream.id)
            ).all()
            excluded.extend((float(start), float(end)) for start, end in existing_moments)

        # --- Определение параметров и извлечение звука ---
        try:
            media = probe_media(
                source_path,
                ffmpeg_binary=settings.ffmpeg_binary,
                ffprobe_binary=settings.ffprobe_binary,
            )
        except MediaToolError as exc:
            raise AnalysisError(str(exc)) from exc

        if not media.has_video:
            raise AnalysisError("В файле нет видеодорожки.")
        duration = float(media.duration or 0.0)
        if duration < 3.0:
            raise AnalysisError(
                "Видео слишком короткое для анализа (меньше 3 секунд) или не удалось определить длительность."
            )

        with ctx.session() as session:
            stream = session.get(Stream, stream_id)
            if stream is not None:
                stream.duration_seconds = round(duration, 3)

        frames = []
        if media.has_audio:
            wav_path = workdir / "audio.wav"
            if extract_analysis_audio(source_path, wav_path, ffmpeg_binary=settings.ffmpeg_binary):
                try:
                    frames = analyze_waveform(wav_path)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Не удалось проанализировать громкость потока %s: %s", stream_id, exc)
                    frames = []

        transcript = transcribe_video(source_path, settings)
        segments: list[Segment] = list(transcript.segments) if transcript is not None else []
        language = (transcript.language if transcript is not None else None) or streamer_language

        # --- Оценка и выбор моментов ---
        target_duration = float(values["max_clip_duration_seconds"])
        min_score = int(values["min_highlight_score"])
        limit = int(max_clips if max_clips is not None else settings.max_clips_per_stream)
        limit = max(0, limit)

        choices: list[HighlightChoice] = []
        best_score: int | None = None
        if limit > 0:
            choices, best_score = select_highlights(
                frames=frames,
                segments=segments,
                duration=duration,
                target_duration=target_duration,
                min_score=min_score,
                max_clips=limit,
                excluded_intervals=excluded,
                weights=settings.highlight_weights,
                title=title,
                language=language,
            )

        # --- Сохранение результатов ---
        created = 0
        with ctx.session() as session:
            stream = session.get(Stream, stream_id)
            if stream is None:
                raise AnalysisError("Поток был удалён во время анализа.")
            default_banner = get_default_banner(session)
            for choice in choices:
                start = round(max(0.0, min(choice.start, duration - 0.1)), 2)
                end = round(min(duration, choice.end), 2)
                if end - start < 3.0:
                    continue
                moment = Moment(
                    stream_id=stream.id,
                    start_time=start,
                    end_time=end,
                    category=choice.category,
                    score=choice.total,
                    explanation=choice.explanation,
                    transcript=choice.transcript or None,
                    language=choice.language,
                    score_details={
                        "components": choice.components,
                        "weights": settings.highlight_weights,
                        "signals": choice.signals,
                        "category": choice.category,
                    },
                    transcript_segments=serialize_segments(segments) if segments else None,
                )
                session.add(moment)
                session.flush()
                session.add(ProcessedInterval(stream_id=stream.id, start_time=start, end_time=end))
                clip = Clip(
                    moment_id=moment.id,
                    status="pending_render",
                    source_start=start,
                    source_end=end,
                    duration=round(end - start, 2),
                )
                session.add(clip)
                session.flush()
                session.add(
                    ClipSettings(
                        clip_id=clip.id,
                        crop_template=values["crop_template"],
                        subtitle_style=values["subtitle_style"],
                        subtitles_enabled=bool(segments),
                        language=choice.language,
                        banner_id=default_banner.id if default_banner is not None else None,
                        banner_duration=3.0 if default_banner is not None else None,
                        banner_start_seconds=0.0 if default_banner is not None else None,
                        banner_placement=(
                            default_banner.placement if default_banner is not None else "top_right"
                        ),
                    )
                )
                session.add(
                    ClipEvent(
                        clip_id=clip.id,
                        action="moment_found",
                        details={
                            "score": choice.total,
                            "category": choice.category,
                            "start": start,
                            "end": end,
                        },
                    )
                )
                session.flush()
                ensure_metadata_for_clip(
                    session,
                    clip.id,
                    auto_description=bool(values["auto_description"]),
                    auto_hashtags=bool(values["auto_hashtags"]),
                )
                created += 1

            stream.status = "analyzed"
            stream.processed_at = utcnow()
            stream.error_message = None
            if created:
                message = f"Найдено моментов: {created} (лучшая оценка {best_score}/100, порог {min_score})."
            elif limit == 0:
                message = "Дневной лимит нарезок уже достигнут — новые нарезки не создавались."
            elif best_score is None:
                message = "Подходящих окон для анализа не осталось (поток уже обработан)."
            else:
                message = (
                    f"Подходящих моментов не найдено: лучшая оценка {best_score}/100 "
                    f"ниже порога {min_score}."
                )

        return AnalysisResult(
            stream_id=stream_id,
            streamer_name=streamer_name,
            ok=True,
            clips_created=created,
            best_score=best_score,
            message=message,
            min_score=min_score,
            speech_used=bool(segments),
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
