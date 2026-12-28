"""Фоновая очередь обработки: Twitch, incoming, анализ, сборка, публикации.

Очередь хранится в базе данных (статусы записей), поэтому задачи переживают
перезапуск. Тяжёлые операции (анализ и рендер) выполняются в отдельных потоках,
чтобы не блокировать event loop Telegram-бота и OAuth-сервер.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.context import AppContext
from app.models import Clip, Stream, Streamer
from app.models.base import utcnow
from app.services.clip_service import ClipError, add_event, load_clip_detail, render_clip_job
from app.services.highlight_service import AnalysisError, analyze_stream
from app.services.publication_service import (
    process_pending_publications,
    recover_interrupted_publications,
)
from app.services.settings_service import get_all_settings
from app.services.source_service import scan_incoming
from app.services.storage import storage_path
from app.services.system_service import is_running
from app.services.twitch_discovery import discover_twitch

logger = logging.getLogger(__name__)

Notifier = Callable[[str], Awaitable[None]]
VideoNotifier = Callable[..., Awaitable[None]]


def remaining_daily_clips(session: Session) -> int:
    """Сколько ещё нарезок можно создать сегодня (лимит из настроек)."""
    values = get_all_settings(session)
    limit = int(values["max_clips_per_day"])
    now = utcnow()
    day_start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    created_today = int(
        session.scalar(select(func.count()).select_from(Clip).where(Clip.created_at >= day_start)) or 0
    )
    return max(0, limit - created_today)


def recover_interrupted_jobs(ctx: AppContext) -> dict[str, int]:
    """Готовит очередь к запуску после перезапуска процесса.

    * analyzing → pending_analysis (поток анализируется заново);
    * rendering → pending_render (сборка безопасна для повтора);
    * publishing → failed (публикация могла успеть — автоматически не повторяем).
    """
    recovered = {"streams": 0, "clips": 0, "publications": 0}
    with ctx.session() as session:
        for stream in session.scalars(select(Stream).where(Stream.status == "analyzing")).all():
            stream.status = "pending_analysis"
            stream.error_message = None
            recovered["streams"] += 1
        for clip in session.scalars(select(Clip).where(Clip.status == "rendering")).all():
            clip.status = "pending_render"
            clip.error_message = None
            recovered["clips"] += 1
    recovered["publications"] = recover_interrupted_publications(ctx)
    if any(recovered.values()):
        logger.info(
            "Recovered interrupted jobs: streams=%s, clips=%s, publications=%s",
            recovered["streams"],
            recovered["clips"],
            recovered["publications"],
        )
    return recovered


class Worker:
    """Единый фоновый обработчик очередей."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        notifier: Notifier | None = None,
        video_notifier: VideoNotifier | None = None,
        poll_interval: float = 1.5,
        enable_twitch: bool = True,
    ) -> None:
        self.ctx = ctx
        self.notifier = notifier
        self.video_notifier = video_notifier
        self.poll_interval = max(0.05, poll_interval)
        self.enable_twitch = enable_twitch
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._last_twitch_check = 0.0
        self._last_incoming_scan = 0.0

    async def _notify(self, text: str) -> None:
        if self.notifier is None:
            return
        try:
            await self.notifier(text)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось отправить уведомление в Telegram")

    async def _notify_video(self, path, caption: str) -> None:
        """Отправляет готовое видео владельцу; при сбое — обычное текстовое уведомление."""
        if self.video_notifier is None:
            await self._notify(caption)
            return
        try:
            await self.video_notifier(path, caption)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось отправить видео нарезки в Telegram")
            await self._notify(caption)

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        recover_interrupted_jobs(self.ctx)
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="stream-clipper-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.exception("Worker stopped with unexpected error")

    async def _run_loop(self) -> None:
        logger.info("Background worker started (poll_interval=%.2fs)", self.poll_interval)
        try:
            while not self._stop_event.is_set():
                worked = False
                try:
                    worked = await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    logger.exception("Worker iteration failed")
                if not worked:
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
                    except asyncio.TimeoutError:
                        pass
        finally:
            logger.info("Background worker stopped")

    async def run_once(self, *, allow_discovery: bool = True, force_scan: bool = False) -> bool:
        """Один проход по очереди. Возвращает True, если была выполнена работа."""
        ctx = self.ctx
        with ctx.session() as session:
            running = is_running(session)
        if not running:
            return False

        worked = False

        # 1. Папка incoming — забираем новые файлы (не зависит от паузы рождения задач)
        now = time.monotonic()
        if force_scan or now - self._last_incoming_scan >= 3.0:
            self._last_incoming_scan = now
            outcomes = await asyncio.to_thread(scan_incoming, ctx)
            for outcome in outcomes:
                worked = True
                if outcome.ok:
                    logger.info("Incoming accepted: %s", outcome.filename)
                else:
                    await self._notify(
                        f"⚠️ Файл «{outcome.filename}» не принят: {outcome.message}"
                    )

        # 2. Мониторинг Twitch (не чаще интервала из настроек)
        if allow_discovery and self.enable_twitch:
            with ctx.session() as session:
                values = get_all_settings(session)
                interval_seconds = int(values["twitch_check_interval_minutes"]) * 60
                has_tracked = (
                    session.scalar(
                        select(Streamer.id).where(Streamer.tracking_enabled.is_(True)).limit(1)
                    )
                    is not None
                )
            if (
                ctx.settings.twitch_configured
                and has_tracked
                and (self._last_twitch_check == 0.0 or now - self._last_twitch_check >= interval_seconds)
            ):
                self._last_twitch_check = now
                worked = await self._run_twitch_discovery() or worked

        # 3. Анализ потоков
        if await self._process_one_analysis():
            worked = True

        # 4. Сборка нарезок
        if await self._process_one_render():
            worked = True

        # 5. Публикации
        processed = await process_pending_publications(ctx, limit=5, notifier=self.notifier)
        if processed:
            worked = True

        return worked

    # ------------------------------------------------------------------
    # Twitch
    # ------------------------------------------------------------------

    async def _run_twitch_discovery(self) -> bool:
        result = await discover_twitch(self.ctx)
        if not result.configured:
            return False
        if result.new_items:
            titles = "; ".join(result.new_titles[:5])
            tail = f" и ещё {result.new_items - 5}" if result.new_items > 5 else ""
            await self._notify(
                f"📡 Twitch: найдено новых материалов — {result.new_items} ({titles}{tail}).\n"
                "Официальный Twitch API не выдаёт файлы видео, поэтому материалы сохранены "
                "со статусом «ожидает источник». Чтобы обработать их, загрузите разрешённое "
                "видео в разделе «📡 Мои стримеры» или положите файл в storage/incoming "
                "с именем «стример__Название.mp4»."
            )
        if result.errors:
            await self._notify(
                "⚠️ Twitch: не удалось проверить часть каналов:\n• " + "\n• ".join(result.errors[:3])
            )
        return bool(result.new_items)

    # ------------------------------------------------------------------
    # Анализ
    # ------------------------------------------------------------------

    async def _process_one_analysis(self) -> bool:
        ctx = self.ctx
        with ctx.session() as session:
            remaining = remaining_daily_clips(session)
            if remaining <= 0:
                return False
            stream = session.scalar(
                select(Stream)
                .where(Stream.status == "pending_analysis")
                .order_by(Stream.id.asc())
                .limit(1)
            )
            if stream is None:
                return False
            if not stream.source_path:
                stream.status = "failed"
                stream.error_message = "У потока нет локального видеофайла. Загрузите разрешённое видео в боте."
                return True
            stream_id = stream.id
            streamer = session.get(Streamer, stream.streamer_id)
            streamer_name = streamer.username if streamer is not None else "стример"
            stream.status = "analyzing"
            stream.error_message = None

        try:
            result = await asyncio.to_thread(analyze_stream, ctx, stream_id, max_clips=remaining)
        except AnalysisError as exc:
            message = str(exc)
            with ctx.session() as session:
                row = session.get(Stream, stream_id)
                if row is not None:
                    row.status = "failed"
                    row.error_message = message
            logger.warning("Analysis failed for stream %s: %s", stream_id, message)
            await self._notify(f"⚠️ Не удалось проанализировать видео ({streamer_name}): {message}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected analysis error for stream %s", stream_id)
            message = f"Внутренняя ошибка анализа: {type(exc).__name__}"
            with ctx.session() as session:
                row = session.get(Stream, stream_id)
                if row is not None:
                    row.status = "failed"
                    row.error_message = message
            await self._notify(f"⚠️ Не удалось проанализировать видео ({streamer_name}): {message}")
        else:
            logger.info("Analysis finished for stream %s: %s", stream_id, result.message)
            if result.clips_created:
                await self._notify(
                    f"🎬 Анализ завершён ({streamer_name}): {result.message}\n"
                    f"Создано нарезок: {result.clips_created}. Идёт сборка видео — готовая нарезка "
                    "появится в разделе «🎬 Новые нарезки»."
                )
            elif result.best_score is not None and result.best_score < result.min_score:
                await self._notify(
                    f"🔎 Анализ завершён ({streamer_name}): {result.message}\n"
                    "Порог можно изменить в «⚙️ Настройки»."
                )
        return True

    # ------------------------------------------------------------------
    # Сборка
    # ------------------------------------------------------------------

    async def _process_one_render(self) -> bool:
        ctx = self.ctx
        with ctx.session() as session:
            clip = session.scalar(
                select(Clip)
                .where(Clip.status == "pending_render")
                .order_by(Clip.id.asc())
                .limit(1)
            )
            if clip is None:
                return False
            clip_id = clip.id
            clip.status = "rendering"
            clip.error_message = None
            clip.processing_started_at = utcnow()
            add_event(session, clip_id, "render_started")

        try:
            info = await asyncio.to_thread(render_clip_job, ctx, clip_id)
        except ClipError as exc:
            message = str(exc)
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                if clip is not None:
                    clip.status = "failed"
                    clip.error_message = message[:1000]
                    clip.processing_finished_at = utcnow()
                    add_event(session, clip_id, "render_failed", {"error": message[:500]})
            logger.warning("Render failed for clip %s: %s", clip_id, message)
            await self._notify(
                f"⚠️ Не удалось собрать нарезку #{clip_id}: {message}\n"
                "Причину можно исправить и повторить сборку в разделе «🎬 Новые нарезки»."
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unexpected render error for clip %s", clip_id)
            message = f"Внутренняя ошибка сборки видео: {type(exc).__name__}"
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                if clip is not None:
                    clip.status = "failed"
                    clip.error_message = message
                    clip.processing_finished_at = utcnow()
                    add_event(session, clip_id, "render_failed", {"error": message})
            await self._notify(f"⚠️ Не удалось собрать нарезку #{clip_id}: {message}")
        else:
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                if clip is not None:
                    clip.file_path = info.file_path
                    clip.thumbnail_path = info.thumbnail_path
                    clip.duration = round(info.duration, 2)
                    clip.status = "ready_for_review"
                    clip.error_message = None
                    clip.processing_finished_at = utcnow()
                    add_event(
                        session,
                        clip_id,
                        "render_finished",
                        {
                            "duration": round(info.duration, 2),
                            "layout": info.used_layout,
                            "subtitles": info.subtitles_written,
                            "face_detected": info.face_detected,
                        },
                    )
            with ctx.session() as session:
                detail = load_clip_detail(session, clip_id)
            if detail is not None:
                caption = (
                    f"✅ Нарезка #{clip_id} готова к проверке\n"
                    f"Стример: {detail.streamer_name}\n"
                    f"Оценка: {detail.score}/100\n"
                    f"Длительность: {round(detail.duration or 0)} сек\n\n"
                    "Откройте «🎬 Новые нарезки», чтобы отредактировать и одобрить нарезку "
                    "или отклонить её."
                )
                video_path = None
                if detail.file_path:
                    try:
                        video_path = storage_path(ctx.settings, detail.file_path)
                    except Exception:  # noqa: BLE001
                        video_path = None
                if video_path is not None and video_path.exists():
                    # Готовое смонтированное видео сразу уходит владельцу
                    await self._notify_video(video_path, caption)
                else:
                    await self._notify(caption)
        return True
