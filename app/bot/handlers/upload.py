"""Загрузка разрешённого видео для стримера: файл из Telegram или публичная ссылка."""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from urllib.parse import urlparse

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.helpers import safe_edit
from app.bot.keyboards import upload_prompt_keyboard
from app.bot.views import get_streamer_card_view
from app.context import AppContext
from app.models import Stream
from app.services import source_service, streamer_service
from app.services.storage import storage_path

logger = logging.getLogger(__name__)

router = Router(name="upload")


class UploadStates(StatesGroup):
    waiting_video = State()


def _int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _temp_dir(app: AppContext) -> Path:
    directory = app.settings.storage_dir / "temporary"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


async def _prompt_upload(callback: CallbackQuery, app: AppContext, streamer_id: int, note: str = "") -> None:
    with app.session() as session:
        streamer = streamer_service.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        name = streamer.username
        allowed = streamer_service.has_processing_permission(streamer)
    if not allowed:
        await callback.answer(
            "Сначала подтвердите права на контент этого стримера: источник права, монтаж и "
            "распространение, затем нажмите «✅ Подтвердить права».",
            show_alert=True,
        )
        return
    text = texts.streamer_upload_prompt(name, "storage/incoming")
    if note:
        text = note + "\n\n" + text
    message = callback.message
    if isinstance(message, Message):
        await message.answer(text, reply_markup=upload_prompt_keyboard(streamer_id))


@router.callback_query(F.data.startswith("upl:start:"))
async def start_upload(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = streamer_service.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        name = streamer.username
        allowed = streamer_service.has_processing_permission(streamer)
    if not allowed:
        await callback.answer(
            "Сначала подтвердите права на контент этого стримера: источник права, монтаж и "
            "распространение, затем нажмите «✅ Подтвердить права».",
            show_alert=True,
        )
        return
    await state.set_state(UploadStates.waiting_video)
    await state.update_data(streamer_id=streamer_id, streamer_name=name)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await message.answer(
            texts.streamer_upload_prompt(name, "storage/incoming"),
            reply_markup=upload_prompt_keyboard(streamer_id),
        )


@router.callback_query(F.data == "upl:cancel")
async def cancel_upload(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    await state.clear()
    if streamer_id is not None:
        view = get_streamer_card_view(app, streamer_id)
        if view is not None:
            await safe_edit(callback, view[0], view[1])
            await callback.answer("Загрузка отменена")
            return
    await callback.answer("Загрузка отменена")


def _stream_title(app: AppContext, stream_id: int) -> str:
    with app.session() as session:
        stream = session.get(Stream, stream_id)
        return (stream.title if stream is not None and stream.title else "Видео")


async def _accept_file(
    message: Message,
    app: AppContext,
    state: FSMContext,
    *,
    file_id: str,
    file_name: str | None,
    mime_type: str | None,
    file_size: int | None,
    title_hint: str | None,
) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    streamer_name = str(data.get("streamer_name") or "стример")
    if streamer_id is None:
        await state.clear()
        await message.answer("Сессия загрузки устарела. Откройте «📡 Мои стримеры» и начните заново.")
        return
    max_bytes = app.settings.max_upload_size_mb * 1024 * 1024
    if file_size and file_size > max_bytes:
        await message.answer(
            f"⚠️ Файл больше допустимого размера ({app.settings.max_upload_size_mb} МБ). "
            "Отправьте файл меньше или положите его в storage/incoming."
        )
        return
    original = file_name or "video.mp4"
    suffix = Path(original).suffix.lower()
    if suffix not in source_service.VIDEO_EXTENSIONS:
        # Тип может не передаваться Telegram — тогда пробуем расширение по умолчанию
        original = f"{Path(original).stem or 'video'}.mp4"
        suffix = ".mp4"
    temp_path = _temp_dir(app) / f"tg_{uuid.uuid4().hex}{suffix}"
    try:
        await message.bot.download(file_id, destination=temp_path)
    except TelegramAPIError as exc:
        temp_path.unlink(missing_ok=True)
        logger.warning("Telegram download failed: %s", exc)
        await message.answer(
            "⚠️ Не удалось скачать файл из Telegram. Обычно Bot API позволяет скачивать файлы "
            "до 20 МБ (до 2 ГБ — при собственном Bot API-сервере). Большие записи положите в "
            f"папку storage/incoming с именем «{streamer_name}__Название.mp4» — система "
            "подхватит их автоматически."
        )
        return
    except Exception as exc:  # noqa: BLE001
        temp_path.unlink(missing_ok=True)
        logger.exception("Unexpected Telegram download error")
        await message.answer(f"⚠️ Не удалось скачать файл из Telegram ({type(exc).__name__}).")
        return

    title = (title_hint or "").strip() or Path(file_name or "").stem or None
    try:
        stream_id = await asyncio.to_thread(
            source_service.ingest_file,
            app,
            streamer_id,
            temp_path,
            original_name=file_name or original,
            title=title,
            move=True,
        )
    except source_service.SourceError as exc:
        await message.answer(f"⚠️ Видео не принято: {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected ingest error")
        await message.answer(f"⚠️ Видео не принято: внутренняя ошибка ({type(exc).__name__}).")
        return
    finally:
        temp_path.unlink(missing_ok=True)

    await state.clear()
    final_title = _stream_title(app, stream_id)
    logger.info("Video accepted via Telegram: stream_id=%s streamer=%s", stream_id, streamer_name)
    await message.answer(texts.video_accepted_text(streamer_name, stream_id, final_title))


@router.message(UploadStates.waiting_video, F.video)
async def receive_video(message: Message, app: AppContext, state: FSMContext) -> None:
    video = message.video
    await _accept_file(
        message,
        app,
        state,
        file_id=video.file_id,
        file_name=video.file_name,
        mime_type=video.mime_type,
        file_size=video.file_size,
        title_hint=message.caption,
    )


@router.message(UploadStates.waiting_video, F.animation)
async def receive_animation(message: Message, app: AppContext, state: FSMContext) -> None:
    # Видео, отправленное без звука, Telegram может прислать как animation (MP4)
    animation = message.animation
    if animation is None:
        return
    await _accept_file(
        message,
        app,
        state,
        file_id=animation.file_id,
        file_name=animation.file_name or "video.mp4",
        mime_type=animation.mime_type,
        file_size=animation.file_size,
        title_hint=message.caption,
    )


@router.message(UploadStates.waiting_video, F.document)
async def receive_document(message: Message, app: AppContext, state: FSMContext) -> None:
    document = message.document
    if document is None:
        return
    await _accept_file(
        message,
        app,
        state,
        file_id=document.file_id,
        file_name=document.file_name,
        mime_type=document.mime_type,
        file_size=document.file_size,
        title_hint=message.caption,
    )


@router.message(UploadStates.waiting_video, F.text, ~F.text.startswith("/"))
async def receive_url(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    streamer_name = str(data.get("streamer_name") or "стример")
    url = (message.text or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        await message.answer(
            "⚠️ Отправьте публичную ссылку, начинающуюся с http:// или https://, либо "
            "видео/файл. Для отмены нажмите «✖️ Отмена».",
            reply_markup=upload_prompt_keyboard(streamer_id or 0) if streamer_id else None,
        )
        return
    temp_path = _temp_dir(app) / f"url_{uuid.uuid4().hex}.mp4"
    processing = await message.answer("⏳ Скачиваю видео по ссылке…")
    try:
        downloaded_path, filename = await source_service.download_video_from_url(app, url, temp_path)
        stream_id = await asyncio.to_thread(
            source_service.ingest_file,
            app,
            streamer_id,
            downloaded_path,
            original_name=filename,
            title=Path(filename).stem,
            move=True,
        )
    except source_service.SourceError as exc:
        await processing.edit_text(f"⚠️ Видео не принято: {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected URL download error")
        await processing.edit_text(f"⚠️ Видео не принято: внутренняя ошибка ({type(exc).__name__}).")
        return
    finally:
        temp_path.unlink(missing_ok=True)

    await state.clear()
    final_title = _stream_title(app, stream_id)
    logger.info("Video accepted via URL: stream_id=%s streamer=%s", stream_id, streamer_name)
    await processing.edit_text(texts.video_accepted_text(streamer_name, stream_id, final_title))


@router.message(UploadStates.waiting_video, ~F.text.startswith("/"))
async def receive_upload_other(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    await message.answer(
        "📎 Отправьте видео, файл с видео или публичную http(s)-ссылку. Фото и другие файлы "
        "для загрузки потока не подходят. Для отмены нажмите «✖️ Отмена».",
        reply_markup=upload_prompt_keyboard(streamer_id) if streamer_id else None,
    )
