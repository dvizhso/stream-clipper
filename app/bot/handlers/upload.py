"""Загрузка разрешённого видео для стримера: файл из Telegram или публичная ссылка."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from pathlib import Path
from urllib.parse import urlparse

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from app.bot import texts
from app.bot.helpers import safe_edit
from app.bot.keyboards import main_menu_keyboard, upload_prompt_keyboard
from app.bot.views import get_streamer_card_view
from app.context import AppContext
from app.models import Stream, Streamer
from app.services import source_service, streamer_service

logger = logging.getLogger(__name__)

router = Router(name="upload")

# Стандартный Telegram Bot API отдаёт ботам файлы только до 20 МБ.
TELEGRAM_BOT_API_DOWNLOAD_LIMIT = 20_000_000


class UploadStates(StatesGroup):
    waiting_video = State()


def telegram_file_limit_message(settings, file_size: int | None, streamer_name: str) -> str | None:
    """Пояснение для файла больше лимита скачивания стандартного Bot API (или None)."""
    if not file_size or file_size <= TELEGRAM_BOT_API_DOWNLOAD_LIMIT or settings.telegram_api_base_url:
        return None
    incoming_dir = (settings.storage_dir / "incoming").resolve()
    return (
        "⚠️ Файл больше 20 МБ: стандартный Telegram Bot API не позволяет ботам скачивать "
        "такие файлы (даже если Telegram принял ваше сообщение).\n\n"
        "Как запустить авто-монтаж:\n"
        f"1. Скопируйте файл в папку {incoming_dir}\n"
        f"2. Назовите его «{streamer_name}__Название.mp4» (два подчёркивания).\n"
        "Бот сам подхватит его в течение нескольких секунд, проанализирует и пришлёт "
        "готовые нарезки в чат.\n\n"
        "Альтернатива для загрузки прямо в Telegram — собственный локальный Bot API-сервер "
        "(до 2 ГБ, переменная TELEGRAM_API_BASE_URL в .env)."
    )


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
    limit_note = telegram_file_limit_message(app.settings, file_size, streamer_name)
    if limit_note:
        logger.info(
            "Telegram upload for %s exceeds Bot API download limit: file_size=%s",
            streamer_name,
            file_size,
        )
        await message.answer(limit_note)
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


async def _accept_url(
    message: Message,
    app: AppContext,
    state: FSMContext,
    *,
    streamer_id: int,
    streamer_name: str,
    url: str,
) -> None:
    """Скачивает видео по публичной прямой ссылке и ставит поток в очередь анализа."""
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
    if streamer_id is None:
        await state.clear()
        await message.answer("Сессия загрузки устарела. Откройте «📡 Мои стримеры» и начните заново.")
        return
    await _accept_url(message, app, state, streamer_id=streamer_id, streamer_name=streamer_name, url=url)


@router.message(UploadStates.waiting_video, ~F.text.startswith("/"))
async def receive_upload_other(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    await message.answer(
        "📎 Отправьте видео, файл с видео или публичную http(s)-ссылку. Фото и другие файлы "
        "для загрузки потока не подходят. Для отмены нажмите «✖️ Отмена».",
        reply_markup=upload_prompt_keyboard(streamer_id) if streamer_id else None,
    )


# ---------------------------------------------------------------------------
# Видео, отправленное боту напрямую (без выбора стримера в меню)
# ---------------------------------------------------------------------------


_URL_RE = re.compile(r"https?://[^\s<>\"']+")


async def _resolve_direct_target(message: Message, app: AppContext) -> tuple[int, str] | None:
    """Определяет стримера для видео/ссылки из чата; при неоднозначности отвечает подсказкой."""
    with app.session() as session:
        streamers = list(session.scalars(select(Streamer).order_by(Streamer.id)).all())
        eligible = [item for item in streamers if streamer_service.has_processing_permission(item)]
        target: tuple[int, str] | None = None
        if len(eligible) == 1:
            target = (eligible[0].id, eligible[0].username)
        elif not eligible and len(streamers) == 1:
            # Единственный стример без подтверждённых прав: покажем понятную причину отказа
            target = (streamers[0].id, streamers[0].username)
        eligible_names = ", ".join(item.username for item in eligible[:10])
        total = len(streamers)

    if target is not None:
        return target
    if total == 0:
        await message.answer(
            "⚠️ Сначала добавьте стримера и подтвердите права на его контент: "
            "«📡 Мои стримеры» → «➕ Добавить стримера». После этого видео и ссылки можно будет "
            "просто отправлять боту в чат — авто-монтаж запустится сам.",
            reply_markup=main_menu_keyboard(),
        )
        return None
    if not eligible:
        await message.answer(
            "⚠️ Ни у одного стримера пока не подтверждены права на контент. Откройте "
            "«📡 Мои стримеры» → карточку стримера и подтвердите права, затем отправьте видео снова.",
            reply_markup=main_menu_keyboard(),
        )
        return None
    await message.answer(
        "⚠️ В системе несколько стримеров с подтверждёнными правами "
        f"({eligible_names}). Чтобы выбрать, для какого из них видео, откройте "
        "«📡 Мои стримеры» → нужный стример → «📤 Загрузить видео» и отправьте видео туда.",
        reply_markup=main_menu_keyboard(),
    )
    return None


async def _handle_direct_media(
    message: Message,
    app: AppContext,
    state: FSMContext,
    *,
    kind: str,
    file_id: str,
    file_name: str | None,
    mime_type: str | None,
    file_size: int | None,
    title_hint: str | None,
) -> None:
    """Запускает авто-монтаж для видео из чата, если стример определяется однозначно."""
    target = await _resolve_direct_target(message, app)
    if target is None:
        return
    target_id, target_name = target
    logger.info(
        "Direct %s received from Telegram for auto-editing: streamer=%s file_size=%s",
        kind,
        target_name,
        file_size,
    )
    await state.set_state(UploadStates.waiting_video)
    await state.update_data(streamer_id=target_id, streamer_name=target_name)
    await _accept_file(
        message,
        app,
        state,
        file_id=file_id,
        file_name=file_name,
        mime_type=mime_type,
        file_size=file_size,
        title_hint=title_hint,
    )


@router.message(StateFilter(None), F.video)
async def direct_video(message: Message, app: AppContext, state: FSMContext) -> None:
    video = message.video
    if video is None:
        return
    await _handle_direct_media(
        message,
        app,
        state,
        kind="video",
        file_id=video.file_id,
        file_name=video.file_name,
        mime_type=video.mime_type,
        file_size=video.file_size,
        title_hint=message.caption,
    )


@router.message(StateFilter(None), F.animation)
async def direct_animation(message: Message, app: AppContext, state: FSMContext) -> None:
    animation = message.animation
    if animation is None:
        return
    await _handle_direct_media(
        message,
        app,
        state,
        kind="animation",
        file_id=animation.file_id,
        file_name=animation.file_name or "video.mp4",
        mime_type=animation.mime_type,
        file_size=animation.file_size,
        title_hint=message.caption,
    )


@router.message(StateFilter(None), F.document)
async def direct_document(message: Message, app: AppContext, state: FSMContext) -> None:
    document = message.document
    if document is None:
        return
    suffix = Path(document.file_name or "").suffix.lower()
    mime = (document.mime_type or "").lower()
    if not mime.startswith("video/") and suffix not in source_service.VIDEO_EXTENSIONS:
        await message.answer(texts.non_text_text(), reply_markup=main_menu_keyboard())
        return
    await _handle_direct_media(
        message,
        app,
        state,
        kind="document",
        file_id=document.file_id,
        file_name=document.file_name,
        mime_type=document.mime_type,
        file_size=document.file_size,
        title_hint=message.caption,
    )


def _looks_like_link(message: Message) -> bool:
    return bool(_URL_RE.search(message.text or ""))


def _is_unsupported_page_link(url: str) -> bool:
    """Ссылки на страницы Twitch/YouTube: официальные API не отдают видеофайл."""
    host = (urlparse(url).hostname or "").lower()
    return (
        host == "twitch.tv"
        or host.endswith(".twitch.tv")
        or host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtu.be"
    )


@router.message(StateFilter(None), F.text, _looks_like_link)
async def direct_link(message: Message, app: AppContext, state: FSMContext) -> None:
    """Прямая ссылка на видеофайл в чате: скачивает и сразу ставит в очередь авто-монтажа."""
    match = _URL_RE.search(message.text or "")
    if match is None:
        return
    url = match.group(0).rstrip(".,;:!?)]}\"'»")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        await message.answer(
            "⚠️ Отправьте публичную ссылку, начинающуюся с http:// или https://.",
            reply_markup=main_menu_keyboard(),
        )
        return
    if _is_unsupported_page_link(url):
        await message.answer(
            "⚠️ По ссылке на страницу Twitch или YouTube бот не может скачать запись: "
            "официальные API этих платформ не выдают видеофайлы, а обходные загрузчики "
            "проект не использует.\n\n"
            "Что подойдёт:\n"
            "• прямая ссылка на видеофайл (MP4, MOV, WEBM, MKV и др.) — пришлите её в чат;\n"
            "• видео или файл с видео прямо в чат (до 20 МБ);\n"
            "• запись в папке storage/incoming с именем «стример__Название.mp4» (для больших файлов).",
            reply_markup=main_menu_keyboard(),
        )
        return
    target = await _resolve_direct_target(message, app)
    if target is None:
        return
    target_id, target_name = target
    logger.info(
        "Direct video link received from Telegram: host=%s streamer=%s",
        parsed.hostname,
        target_name,
    )
    await _accept_url(message, app, state, streamer_id=target_id, streamer_name=target_name, url=url)
