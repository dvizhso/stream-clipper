"""Библиотека баннеров: загрузка GIF/PNG/JPG/MP4, размещение, включение, удаление."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.helpers import safe_edit
from app.bot.keyboards import banner_delete_confirm_keyboard, cancel_keyboard
from app.bot.views import get_banner_card_view, get_banners_view
from app.context import AppContext
from app.services import banner_service as svc
from app.services.storage import storage_path

logger = logging.getLogger(__name__)

router = Router(name="banners")


class BannerStates(StatesGroup):
    waiting_file = State()
    waiting_name = State()


def _int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _send(callback: CallbackQuery, text: str, keyboard=None) -> None:
    message = callback.message
    if isinstance(message, Message):
        await message.answer(text, reply_markup=keyboard)


async def _cleanup_temp(app: AppContext, temp_rel: str | None) -> None:
    if not temp_rel:
        return
    try:
        path = storage_path(app.settings, temp_rel)
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Команды
# ---------------------------------------------------------------------------


@router.message(Command("banners"))
async def cmd_banners(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_banners_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("addbanner"))
async def cmd_addbanner(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(BannerStates.waiting_file)
    await message.answer(texts.banner_add_prompt(), reply_markup=cancel_keyboard("ban:cancel"))


@router.message(Command("removebanner"))
async def cmd_removebanner(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_banners_view(app)
    await message.answer(
        "🗑 <b>Удаление баннера</b>\n\nВыберите баннер в списке ниже, откройте его карточку и "
        "нажмите «🗑 Удалить баннер».\n\n" + text,
        reply_markup=keyboard,
    )


# ---------------------------------------------------------------------------
# Список и карточка
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "ban:list")
async def show_banners(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_banners_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "ban:add")
async def start_add_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(BannerStates.waiting_file)
    await callback.answer()
    await _send(callback, texts.banner_add_prompt(), cancel_keyboard("ban:cancel"))


@router.callback_query(F.data == "ban:cancel")
async def cancel_add_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    await _cleanup_temp(app, data.get("temp_rel"))
    text, keyboard = get_banners_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("Добавление отменено")


@router.callback_query(F.data.startswith("ban:open:"))
async def open_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    view = get_banner_card_view(app, banner_id)
    if view is None:
        text, keyboard = get_banners_view(app)
        await safe_edit(callback, text, keyboard)
        await callback.answer("Баннер не найден — возможно, он уже удалён.", show_alert=True)
        return
    await safe_edit(callback, view[0], view[1])
    await callback.answer()


async def _refresh_banner_card(callback: CallbackQuery, app: AppContext, banner_id: int) -> None:
    view = get_banner_card_view(app, banner_id)
    if view is None:
        text, keyboard = get_banners_view(app)
        await safe_edit(callback, text, keyboard)
    else:
        await safe_edit(callback, view[0], view[1])


@router.callback_query(F.data.startswith("ban:default:"))
async def toggle_default(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    with app.session() as session:
        banner = svc.get_banner(session, banner_id)
        if banner is None:
            await callback.answer("Баннер не найден.", show_alert=True)
            return
        value = svc.toggle_default_banner(session, banner)
    logger.info("Banner %s default_enabled=%s", banner_id, value)
    await _refresh_banner_card(callback, app, banner_id)
    await callback.answer(
        "⭐ Баннер назначен по умолчанию" if value else "Баннер больше не по умолчанию"
    )


@router.callback_query(F.data.startswith("ban:toggle:"))
async def toggle_enabled(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    with app.session() as session:
        banner = svc.get_banner(session, banner_id)
        if banner is None:
            await callback.answer("Баннер не найден.", show_alert=True)
            return
        value = svc.toggle_banner_enabled(session, banner)
    logger.info("Banner %s enabled=%s", banner_id, value)
    await _refresh_banner_card(callback, app, banner_id)
    await callback.answer("▶️ Баннер включён" if value else "⏸ Баннер отключён")


@router.callback_query(F.data.startswith("ban:place:"))
async def cycle_placement(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    with app.session() as session:
        banner = svc.get_banner(session, banner_id)
        if banner is None:
            await callback.answer("Баннер не найден.", show_alert=True)
            return
        placement = svc.cycle_banner_placement(session, banner)
    logger.info("Banner %s placement=%s", banner_id, placement)
    await _refresh_banner_card(callback, app, banner_id)
    await callback.answer(f"📍 Размещение: {texts.BANNER_PLACEMENT_LABELS.get(placement, placement)}")


@router.callback_query(F.data.startswith("ban:delete:"))
async def ask_delete_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    with app.session() as session:
        banner = svc.get_banner(session, banner_id)
        name = banner.name if banner is not None else None
    if name is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    text = (
        f"🗑 <b>Удалить баннер «{texts.escape(name)}»?</b>\n\n"
        "Файл баннера будет удалён из storage/banners, а нарезки, где он выбран, останутся "
        "без баннера. Это действие нельзя отменить."
    )
    await safe_edit(callback, text, banner_delete_confirm_keyboard(banner_id))
    await callback.answer()


@router.callback_query(F.data.startswith("ban:delconfirm:"))
async def delete_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    banner_id = _int((callback.data or "").split(":")[-1])
    await state.clear()
    if banner_id is None:
        await callback.answer("Баннер не найден.", show_alert=True)
        return
    with app.session() as session:
        banner = svc.get_banner(session, banner_id)
        if banner is None:
            await callback.answer("Баннер уже удалён.", show_alert=True)
            return
        svc.delete_banner(session, app.settings, banner)
    logger.info("Banner %s deleted", banner_id)
    text, keyboard = get_banners_view(app)
    await safe_edit(callback, "🗑 Баннер удалён.\n\n" + text, keyboard)
    await callback.answer("Баннер удалён")


# ---------------------------------------------------------------------------
# Загрузка файла
# ---------------------------------------------------------------------------


async def _accept_banner_file(
    message: Message,
    app: AppContext,
    state: FSMContext,
    *,
    file_id: str,
    file_name: str | None,
    mime_type: str | None,
    file_size: int | None,
    fallback_name: str,
) -> None:
    if file_size and file_size > svc.MAX_BANNER_SIZE_BYTES:
        await message.answer(
            f"⚠️ Файл слишком большой ({file_size // (1024 * 1024)} МБ). Максимум для баннера — 50 МБ."
        )
        return
    original_name = file_name or fallback_name
    suffix = Path(original_name).suffix.lower() or ".bin"
    temp_dir = app.settings.storage_dir / "temporary"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_rel = f"temporary/banner_{uuid.uuid4().hex}{suffix}"
    temp_path = storage_path(app.settings, temp_rel)
    try:
        await message.bot.download(file_id, destination=temp_path)
    except TelegramAPIError as exc:
        temp_path.unlink(missing_ok=True)
        logger.warning("Telegram banner download failed: %s", exc)
        await message.answer(
            "⚠️ Не удалось скачать файл из Telegram (обычно доступны файлы до 20 МБ). "
            "Попробуйте файл меньшего размера."
        )
        return
    except Exception as exc:  # noqa: BLE001
        temp_path.unlink(missing_ok=True)
        logger.exception("Unexpected banner download error")
        await message.answer(f"⚠️ Не удалось скачать файл ({type(exc).__name__}).")
        return

    try:
        with temp_path.open("rb") as handle:
            head = handle.read(32)
        detected = svc.resolve_banner_type(original_name, mime_type, head)
    except (svc.BannerError, OSError) as exc:
        temp_path.unlink(missing_ok=True)
        await message.answer(f"⚠️ {exc}\nОтправьте другой файл: GIF, PNG, JPG или короткое MP4.")
        return

    await state.update_data(
        temp_rel=temp_rel,
        original_name=original_name,
        mime_type=mime_type or "",
        detected_type=detected,
    )
    await state.set_state(BannerStates.waiting_name)
    await message.answer(
        texts.banner_name_prompt(detected), reply_markup=cancel_keyboard("ban:cancel")
    )


@router.message(BannerStates.waiting_file, F.photo)
async def receive_banner_photo(message: Message, app: AppContext, state: FSMContext) -> None:
    photo = message.photo[-1] if message.photo else None
    if photo is None:
        return
    await _accept_banner_file(
        message,
        app,
        state,
        file_id=photo.file_id,
        file_name="banner.jpg",
        mime_type="image/jpeg",
        file_size=photo.file_size,
        fallback_name="banner.jpg",
    )


@router.message(BannerStates.waiting_file, F.animation)
async def receive_banner_animation(message: Message, app: AppContext, state: FSMContext) -> None:
    animation = message.animation
    if animation is None:
        return
    file_name = animation.file_name or "banner.mp4"
    if not Path(file_name).suffix:
        file_name += ".mp4"
    await _accept_banner_file(
        message,
        app,
        state,
        file_id=animation.file_id,
        file_name=file_name,
        mime_type=animation.mime_type,
        file_size=animation.file_size,
        fallback_name="banner.mp4",
    )


@router.message(BannerStates.waiting_file, F.video)
async def receive_banner_video(message: Message, app: AppContext, state: FSMContext) -> None:
    video = message.video
    if video is None:
        return
    file_name = video.file_name or "banner.mp4"
    if Path(file_name).suffix.lower() != ".mp4":
        # Видео из Telegram приходит в MP4; если имя без расширения — считаем MP4
        if not Path(file_name).suffix:
            file_name += ".mp4"
    await _accept_banner_file(
        message,
        app,
        state,
        file_id=video.file_id,
        file_name=file_name,
        mime_type=video.mime_type or "video/mp4",
        file_size=video.file_size,
        fallback_name="banner.mp4",
    )


@router.message(BannerStates.waiting_file, F.document)
async def receive_banner_document(message: Message, app: AppContext, state: FSMContext) -> None:
    document = message.document
    if document is None:
        return
    await _accept_banner_file(
        message,
        app,
        state,
        file_id=document.file_id,
        file_name=document.file_name,
        mime_type=document.mime_type,
        file_size=document.file_size,
        fallback_name="banner.bin",
    )


@router.message(BannerStates.waiting_file, ~F.text.startswith("/"))
async def receive_banner_other(message: Message, app: AppContext) -> None:
    await message.answer(
        "📎 Отправьте GIF, PNG, JPG или короткое MP4-видео (как файл или медиа). "
        "Для отмены нажмите «✖️ Отмена».",
        reply_markup=cancel_keyboard("ban:cancel"),
    )


@router.message(BannerStates.waiting_name, F.text, ~F.text.startswith("/"))
async def receive_banner_name(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    temp_rel = data.get("temp_rel")
    original_name = str(data.get("original_name") or "banner.bin")
    mime_type = str(data.get("mime_type") or "") or None
    if not temp_rel:
        await state.clear()
        await message.answer("Сессия загрузки устарела. Начните добавление баннера заново.")
        return
    try:
        new_name = svc.validate_banner_name(message.text or "")
    except svc.BannerError as exc:
        await message.answer(f"⚠️ {exc}\nВведите другое название.")
        return
    temp_path = storage_path(app.settings, str(temp_rel))
    try:
        with app.session() as session:
            banner = svc.import_banner_file(
                session,
                app.settings,
                temp_path,
                original_name=original_name,
                mime_type=mime_type,
                name=new_name,
            )
            banner_id = banner.id
    except svc.BannerError as exc:
        await message.answer(f"⚠️ {exc}\nОтправьте файл баннера заново.")
        await state.set_state(BannerStates.waiting_file)
        await state.update_data(temp_rel=None)
        await _cleanup_temp(app, str(temp_rel))
        return
    await _cleanup_temp(app, str(temp_rel))
    await state.clear()
    logger.info("Banner added: id=%s name=%s", banner_id, new_name)
    view = get_banner_card_view(app, banner_id)
    if view is None:
        await message.answer("Баннер добавлен.", reply_markup=None)
        return
    await message.answer(
        "✅ Баннер добавлен в библиотеку.\n\n" + view[0],
        reply_markup=view[1],
    )


@router.message(BannerStates.waiting_name, ~F.text.startswith("/"))
async def receive_banner_name_wrong_type(message: Message, app: AppContext) -> None:
    await message.answer(
        "Введите название баннера текстом (до 100 символов). Для отмены нажмите «✖️ Отмена».",
        reply_markup=cancel_keyboard("ban:cancel"),
    )
