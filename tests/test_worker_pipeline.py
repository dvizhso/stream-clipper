"""Сквозные тесты очереди обработки и действий владельца с нарезкой.

Сквозной тест реально запускает FFmpeg: синтетический ролик → анализ → момент →
рендер 1080×1920 → готовая нарезка. Если imageio-ffmpeg недоступен, тяжёлая
часть пропускается, а проверки статусов/редактирования всё равно выполняются.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from app.context import AppContext
from app.models import (
    Clip,
    ClipEvent,
    ClipMetadata,
    ClipSettings,
    Moment,
    ProcessedInterval,
    Stream,
)
from app.rendering.ffmpeg import probe_media
from app.services import banner_service, clip_service, source_service, streamer_service, system_service
from app.services.clip_service import ClipError
from app.services.migrations import run_migrations
from app.services.settings_service import set_setting
from app.services.worker import Worker, recover_interrupted_jobs
from app.utils.logging import configure_logging, ensure_storage_dirs
from tests.conftest import make_settings, seed_ready_clip

try:
    import imageio_ffmpeg

    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:  # noqa: BLE001
    FFMPEG = None


def _make_ctx(tmp_path: Path, **overrides) -> AppContext:
    settings = make_settings(tmp_path, **overrides)
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)
    return AppContext.create(settings)


def _generate_quiet_then_loud(path: Path, *, duration: float = 8.0) -> Path:
    """Синтетический ролик: первые 4 секунды тихо, затем громко (контраст для оценки)."""
    cmd = [
        FFMPEG,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=640x360:rate=30:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc=if(lt(t\\,4)\\,0.03\\,0.9)*sin(2*PI*440*t):s=48000:d={duration}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr[-500:]
    return path


# ---------------------------------------------------------------------------
# Восстановление очереди после перезапуска
# ---------------------------------------------------------------------------


def test_recover_interrupted_jobs_resets_streams_and_clips(ctx):
    clip_id = seed_ready_clip(ctx, status="rendering")
    with ctx.session() as session:
        stream = session.scalar(select(Stream))
        stream.status = "analyzing"
        clip = session.get(Clip, clip_id)
        clip.error_message = "старая ошибка"
        session.flush()

    recovered = recover_interrupted_jobs(ctx)
    assert recovered == {"streams": 1, "clips": 1, "publications": 0}

    with ctx.session() as session:
        stream = session.scalar(select(Stream))
        assert stream.status == "pending_analysis"
        assert stream.error_message is None
        clip = session.get(Clip, clip_id)
        assert clip.status == "pending_render"
        assert clip.error_message is None

    # Повторный вызов безопасен
    assert recover_interrupted_jobs(ctx) == {"streams": 0, "clips": 0, "publications": 0}


def test_worker_does_nothing_when_system_paused(ctx, tmp_path):
    async def scenario() -> None:
        with ctx.session() as session:
            system_service.set_running(session, False)
            streamer = streamer_service.create_streamer(session, "demo")
            streamer_service.set_permission_source(session, streamer, "Разрешение")
            streamer_service.toggle_editing_allowed(session, streamer)
            streamer_service.toggle_redistribution_allowed(session, streamer)
            streamer_service.verify_permission(session, streamer)
            streamer_id = streamer.id
        video = tmp_path / "video.mp4"
        video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 512)
        stream_id = source_service.ingest_file(ctx, streamer_id, video, original_name="video.mp4")

        worker = Worker(ctx, poll_interval=0.05, enable_twitch=False)
        assert await worker.run_once(allow_discovery=False, force_scan=True) is False
        with ctx.session() as session:
            assert session.get(Stream, stream_id).status == "pending_analysis"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Действия владельца с нарезкой (без FFmpeg)
# ---------------------------------------------------------------------------


def test_clip_review_editing_and_decision_lifecycle(tmp_path):
    ctx = _make_ctx(tmp_path)
    try:
        clip_id = seed_ready_clip(ctx, status="ready_for_review")

        with ctx.session() as session:
            banner = banner_service.import_banner_file(
                session,
                ctx.settings,
                _write_png(tmp_path / "banner.png"),
                original_name="banner.png",
                mime_type="image/png",
                name="Мой баннер",
            )
            banner_id = banner.id

            # Обрезка начала/конца и пересборка
            new_start = clip_service.adjust_start(session, clip_id, 2.0)
            assert new_start == 3.0
            clip = session.get(Clip, clip_id)
            assert clip.status == "pending_render"
            assert clip.duration == pytest.approx(13.0)
            new_end = clip_service.adjust_end(session, clip_id, -1.0)
            assert new_end == 15.0
            assert session.get(Clip, clip_id).duration == pytest.approx(12.0)
            # Минимальная длина фрагмента — 3 секунды
            clip_service.adjust_end(session, clip_id, -100.0)
            assert session.get(Clip, clip_id).duration >= 3.0

            # Оформление
            assert clip_service.cycle_crop_template(session, clip_id) == "facecam_top"
            assert clip_service.cycle_subtitle_style(session, clip_id) == "outlined"
            assert clip_service.toggle_subtitles(session, clip_id) is False
            assert session.get(Clip, clip_id).status == "pending_render"

            # Баннер
            with pytest.raises(ClipError, match="Сначала выберите баннер"):
                clip_service.cycle_banner_placement(session, clip_id)
            selected = clip_service.set_banner(session, clip_id, banner_id)
            assert selected is not None and selected.id == banner_id
            assert clip_service.cycle_banner_placement(session, clip_id) == "center"
            assert clip_service.set_banner(session, clip_id, None) is None
            with pytest.raises(ClipError, match="не найден"):
                clip_service.set_banner(session, clip_id, 99999)

            # Возвращаем нарезку в проверку
            clip = session.get(Clip, clip_id)
            clip.status = "ready_for_review"
            session.flush()

            # Одобрение и сохранение без публикации
            with pytest.raises(ClipError, match="Сначала одобрите"):
                clip_service.save_without_publishing(session, clip_id)
            approved = clip_service.approve_clip(session, clip_id)
            assert approved.status == "approved"
            with pytest.raises(ClipError, match="уже нельзя одобрить"):
                clip_service.approve_clip(session, clip_id)
            with pytest.raises(ClipError, match="редактирование недоступно"):
                clip_service.cycle_crop_template(session, clip_id)
            saved = clip_service.save_without_publishing(session, clip_id)
            assert saved.status == "saved_without_publishing"

            events = [event.action for event in session.scalars(select(ClipEvent)).all()]
            for expected in (
                "trim_changed",
                "crop_changed",
                "subtitle_style_changed",
                "subtitles_toggled",
                "banner_changed",
                "approved",
                "saved_without_publishing",
            ):
                assert expected in events, expected
    finally:
        ctx.dispose()


def test_clip_reject_and_retry_rules(tmp_path):
    ctx = _make_ctx(tmp_path)
    try:
        clip_id = seed_ready_clip(ctx, status="ready_for_review")
        with ctx.session() as session:
            # Повторить сборку можно только у failed
            with pytest.raises(ClipError, match="только для нарезки"):
                clip_service.retry_clip(session, clip_id)
            rejected = clip_service.reject_clip(session, clip_id)
            assert rejected.status == "rejected"
            with pytest.raises(ClipError, match="уже нельзя отклонить"):
                clip_service.reject_clip(session, clip_id)
            with pytest.raises(ClipError, match="уже нельзя одобрить"):
                clip_service.approve_clip(session, clip_id)

        clip_id2 = seed_ready_clip(ctx, status="failed", username="second")
        with ctx.session() as session:
            clip = clip_service.retry_clip(session, clip_id2)
            assert clip.status == "pending_render"
            assert clip.error_message is None
        with ctx.session() as session:
            with pytest.raises(ClipError, match="не найдена"):
                clip_service.approve_clip(session, 987654)
    finally:
        ctx.dispose()


# ---------------------------------------------------------------------------
# Сквозной конвейер с реальным FFmpeg
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not FFMPEG, reason="FFmpeg (imageio-ffmpeg) недоступен")
def test_worker_end_to_end_upload_analysis_render_and_dedup(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(
            tmp_path,
            **{
                "ffmpeg_binary": FFMPEG,
                "ffprobe_binary": "ffprobe-not-installed",
                "speech_provider": "none",
                "ffmpeg_timeout_seconds": 600,
            },
        )
        try:
            work = tmp_path / "work"
            work.mkdir()
            source = _generate_quiet_then_loud(work / "source.mp4")

            from PIL import Image

            banner_file = work / "banner.png"
            Image.new("RGBA", (400, 120), (255, 0, 0, 200)).save(banner_file)

            with ctx.session() as session:
                system_service.set_running(session, True)
                streamer = streamer_service.create_streamer(session, "demo")
                streamer_service.set_permission_source(session, streamer, "Разрешение автора")
                streamer_service.toggle_editing_allowed(session, streamer)
                streamer_service.toggle_redistribution_allowed(session, streamer)
                streamer_service.verify_permission(session, streamer)
                streamer_id = streamer.id
                set_setting(session, "min_highlight_score", 40)
                set_setting(session, "max_clip_duration_seconds", 15)
                banner = banner_service.import_banner_file(
                    session,
                    ctx.settings,
                    banner_file,
                    original_name="banner.png",
                    mime_type="image/png",
                    name="Баннер по умолчанию",
                )
                banner_service.set_default_banner(session, banner)

            stream_id = source_service.ingest_file(
                ctx, streamer_id, source, original_name="stream.mp4", title="Тестовый стрим", move=False
            )

            notes: list[str] = []
            video_notes: list[tuple] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            async def video_notifier(path, caption: str) -> None:
                video_notes.append((Path(path), caption))

            worker = Worker(
                ctx,
                notifier=notifier,
                video_notifier=video_notifier,
                poll_interval=0.05,
                enable_twitch=False,
            )
            for _ in range(6):
                worked = await worker.run_once(allow_discovery=False, force_scan=False)
                with ctx.session() as session:
                    clips = list(session.scalars(select(Clip)).all())
                    if not worked and clips and all(clip.status not in ("pending_render", "rendering") for clip in clips):
                        break

            with ctx.session() as session:
                stream = session.get(Stream, stream_id)
                assert stream.status == "analyzed"
                assert stream.duration_seconds == pytest.approx(8.0, abs=0.2)
                clips = list(session.scalars(select(Clip)).all())
                assert len(clips) == 1
                clip = clips[0]
                clip_id = clip.id
                assert clip.status == "ready_for_review"
                assert clip.error_message is None
                assert clip.file_path == f"clips/clip_{clip_id}.mp4"
                assert clip.thumbnail_path == f"clips/clip_{clip_id}.jpg"
                assert clip.source_start == 0.0 and clip.source_end == pytest.approx(8.0)
                assert clip.duration == pytest.approx(8.0, abs=0.1)
                # Источник короче максимальной длительности — используется весь фрагмент
                assert clip.file_path is not None and (ctx.settings.storage_dir / clip.file_path).is_file()
                assert (ctx.settings.storage_dir / clip.thumbnail_path).is_file()

                moment = session.get(Moment, clip.moment_id)
                assert 40 <= moment.score <= 100
                assert moment.explanation and "Оценка" in moment.explanation
                assert moment.category in {
                    "funny", "unexpected", "emotional", "gameplay", "argument", "victory",
                    "defeat", "statement", "answer", "reaction", "chat", "other",
                }
                assert moment.score_details["components"].keys() == {
                    "emotion", "unexpectedness", "context", "narrative", "short_form"
                }

                intervals = list(session.scalars(select(ProcessedInterval)).all())
                assert len(intervals) == 1
                assert intervals[0].stream_id == stream_id
                assert intervals[0].start_time == pytest.approx(0.0)
                assert intervals[0].end_time == pytest.approx(8.0, abs=0.1)

                metadata = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip_id))
                assert metadata is not None
                assert metadata.description
                assert metadata.hashtags

                settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip_id))
                assert settings_row.banner_id == banner.id
                assert settings_row.banner_placement == "top_right"

                events = {
                    event.action: event
                    for event in session.scalars(select(ClipEvent).where(ClipEvent.clip_id == clip_id)).all()
                }
                assert {"moment_found", "render_started", "render_finished"} <= set(events)
                details = events["render_finished"].details or {}
                assert details["layout"] == "blurred_background"
                assert details["face_detected"] is False
                assert details["subtitles"] is False

            info = probe_media(
                ctx.settings.storage_dir / f"clips/clip_{clip_id}.mp4",
                ffmpeg_binary=FFMPEG,
                ffprobe_binary="ffprobe-not-installed",
            )
            assert (info.width, info.height) == (1080, 1920)
            assert info.video_codec == "h264"
            assert info.audio_codec == "aac"
            assert info.duration == pytest.approx(8.0, abs=0.3)

            assert any("Анализ завершён" in note and "Найдено моментов: 1" in note for note in notes)

            # Готовое смонтированное видео автоматически отправлено владельцу
            # (вместо отдельного текстового уведомления «готова к проверке»)
            assert len(video_notes) == 1
            sent_path, sent_caption = video_notes[0]
            assert sent_path.name == f"clip_{clip_id}.mp4"
            assert sent_path.is_file()
            assert "готова к проверке" in sent_caption
            assert f"#{clip_id}" in sent_caption
            assert not any("готова к проверке" in note for note in notes)

            # Повторный анализ того же потока не создаёт дублей (processed intervals)
            notes_before = len(notes)
            video_notes_before = len(video_notes)
            with ctx.session() as session:
                stream = session.get(Stream, stream_id)
                stream.status = "pending_analysis"
            assert await worker.run_once(allow_discovery=False, force_scan=False) is True
            with ctx.session() as session:
                assert len(session.scalars(select(Clip)).all()) == 1
                assert len(session.scalars(select(ProcessedInterval)).all()) == 1
                stream = session.get(Stream, stream_id)
                assert stream.status == "analyzed"
                assert stream.error_message is None
            # Новых нарезок и уведомлений о них нет — дубли предотвращены
            assert notes[notes_before:] == []
            assert len(video_notes) == video_notes_before
        finally:
            ctx.dispose()

    asyncio.run(scenario())


def _write_png(path: Path) -> Path:
    from PIL import Image

    Image.new("RGBA", (200, 80), (10, 120, 255, 220)).save(path)
    return path
