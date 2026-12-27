"""Стримеры: добавление, карточка, права на контент, пауза, удаление, Twitch."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.helpers import safe_edit, short_alert
from app.bot.keyboards import (
    cancel_keyboard,
    main_menu_keyboard,
    streamer_delete_confirm_keyboard,
)
from app.bot.views import get_streamer_card_view, get_streamers_view
from app.context import AppContext
from app.integrations.twitch import TwitchClient, TwitchError
from app.services import streamer_service as svc
from app.services.content_service import StreamerView
from app.services.twitch_discovery import discover_twitch

logger = logging.getLogger(__name__)

router = Router(name="streamers")


class AddStreamerStates(StatesGroup):
    waiting_username = State()


class StreamerEditStates(StatesGroup):
    waiting_source = State()
    waiting_notes = State()


def _int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _send(callback: CallbackQuery, text: str, keyboard=None) -> None:
    message = callback.message
    if isinstance(message, Message):
        await message.answer(text, reply_markup=keyboard)


# ---------------------------------------------------------------------------
# Команды
# ---------------------------------------------------------------------------


@router.message(Command("streamers"))
async def cmd_streamers(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("addstreamer"))
async def cmd_addstreamer(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(AddStreamerStates.waiting_username)
    await message.answer(
        texts.streamer_add_prompt(app.settings.twitch_configured),
        reply_markup=cancel_keyboard("str:canceladd"),
    )


@router.message(Command("removestreamer"))
async def cmd_removestreamer(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await message.answer(
        "🗑 <b>Удаление стримера</b>\n\nВыберите стримера в списке ниже, откройте его карточку "
        "и нажмите «🗑 Удалить стримера».\n\n" + text,
        reply_markup=keyboard,
    )


# ---------------------------------------------------------------------------
# Список и карточка
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "str:list")
async def show_streamers(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "str:add")
async def start_add_streamer(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(AddStreamerStates.waiting_username)
    await callback.answer()
    await _send(
        callback,
        texts.streamer_add_prompt(app.settings.twitch_configured),
        cancel_keyboard("str:canceladd"),
    )


@router.callback_query(F.data == "str:canceladd")
async def cancel_add_streamer(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("Добавление отменено")


@router.callback_query(F.data == "str:cancel")
async def cancel_streamer_edit(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    await state.clear()
    if streamer_id is None:
        text, keyboard = get_streamers_view(app)
        await safe_edit(callback, text, keyboard)
    else:
        view = get_streamer_card_view(app, streamer_id)
        if view is None:
            text, keyboard = get_streamers_view(app)
            await safe_edit(callback, text, keyboard)
        else:
            await safe_edit(callback, view[0], view[1])
    await callback.answer("Изменение отменено")


@router.callback_query(F.data.startswith("str:open:"))
async def open_streamer(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    view = get_streamer_card_view(app, streamer_id)
    if view is None:
        text, keyboard = get_streamers_view(app)
        await safe_edit(callback, text, keyboard)
        await callback.answer("Стример не найден — возможно, он уже удалён.", show_alert=True)
        return
    await safe_edit(callback, view[0], view[1])
    await callback.answer()


# ---------------------------------------------------------------------------
# Ввод имени нового стримера
# ---------------------------------------------------------------------------


@router.message(AddStreamerStates.waiting_username, F.text, ~F.text.startswith("/"))
async def receive_username(message: Message, app: AppContext, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    try:
        username = svc.normalize_username(raw)
    except svc.StreamerError as exc:
        await message.answer(f"⚠️ {exc}\nПопробуйте ещё раз или нажмите «✖️ Отмена».")
        return

    with app.session() as session:
        if svc.get_streamer_by_username(session, username) is not None:
            await message.answer(
                f"Стример {username} уже добавлен. Откройте «📡 Мои стримеры» или отправьте другое имя.",
                reply_markup=cancel_keyboard("str:canceladd"),
            )
            return

    twitch_id: str | None = None
    if app.settings.twitch_configured:
        client = TwitchClient(
            app.settings.twitch_client_id or "",
            app.settings.twitch_client_secret.get_secret_value()
            if app.settings.twitch_client_secret
            else "",
            base_url=app.settings.twitch_api_base_url,
        )
        try:
            user = await client.get_user_by_login(username)
        except TwitchError as exc:
            logger.warning("Twitch lookup failed for %s: %s", username, exc)
            await message.answer(
                f"⚠️ Не удалось проверить канал {username} через Twitch API: {exc}\n"
                "Проверьте настройки Twitch или попробуйте ещё раз позже. Можно также "
                "отменить добавление и добавить канал без проверки после настройки Twitch.",
                reply_markup=cancel_keyboard("str:canceladd"),
            )
            return
        finally:
            await client.close()
        if user is None:
            await message.answer(
                f"Канал {username} не найден на Twitch. Проверьте имя канала и отправьте ещё раз.",
                reply_markup=cancel_keyboard("str:canceladd"),
            )
            return
        twitch_id = user.get("id")

    try:
        with app.session() as session:
            streamer = svc.create_streamer(session, username, twitch_id=twitch_id)
            streamer_id = streamer.id
    except svc.StreamerError as exc:
        await message.answer(f"⚠️ {exc}", reply_markup=cancel_keyboard("str:canceladd"))
        return

    await state.clear()
    logger.info("Streamer added: id=%s username=%s twitch_id=%s", streamer_id, username, bool(twitch_id))
    view = get_streamer_card_view(app, streamer_id)
    if view is None:
        await message.answer("Стример добавлен.", reply_markup=main_menu_keyboard())
        return
    note = (
        "✅ Стример добавлен и проверен через Twitch API.\n\n"
        if twitch_id
        else "✅ Стример добавлен (без проверки Twitch API — мониторинг канала недоступен).\n\n"
    )
    await message.answer(note + view[0], reply_markup=view[1])


@router.message(AddStreamerStates.waiting_username, ~F.text.startswith("/"))
async def receive_username_wrong_type(message: Message, app: AppContext) -> None:
    await message.answer(
        "Отправьте имя канала Twitch текстом, например: streamer_name. Для отмены нажмите «✖️ Отмена».",
        reply_markup=cancel_keyboard("str:canceladd"),
    )


# ---------------------------------------------------------------------------
# Редактирование прав
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("str:source:"))
async def ask_source(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        username = streamer.username if streamer else None
    if username is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    await state.set_state(StreamerEditStates.waiting_source)
    await state.update_data(streamer_id=streamer_id)
    await callback.answer()
    await _send(callback, texts.streamer_source_prompt(username), cancel_keyboard("str:cancel"))


@router.callback_query(F.data.startswith("str:notes:"))
async def ask_notes(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        username = streamer.username if streamer else None
    if username is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    await state.set_state(StreamerEditStates.waiting_notes)
    await state.update_data(streamer_id=streamer_id)
    await callback.answer()
    await _send(callback, texts.streamer_notes_prompt(username), cancel_keyboard("str:cancel"))


@router.message(StreamerEditStates.waiting_source, F.text, ~F.text.startswith("/"))
async def receive_source(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    if streamer_id is None:
        await state.clear()
        await message.answer("Стример не найден. Откройте «📡 Мои стримеры» заново.")
        return
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await state.clear()
            await message.answer("Стример не найден — возможно, он уже удалён.")
            return
        try:
            svc.set_permission_source(session, streamer, message.text or "")
        except svc.StreamerError as exc:
            await message.answer(f"⚠️ {exc}\nОтправьте другой текст или нажмите «✖️ Отмена».")
            return
    await state.clear()
    logger.info("Streamer permission source updated: streamer_id=%s", streamer_id)
    view = get_streamer_card_view(app, streamer_id)
    if view is not None:
        await message.answer("✅ Источник права сохранён.\n\n" + view[0], reply_markup=view[1])


@router.message(StreamerEditStates.waiting_notes, F.text, ~F.text.startswith("/"))
async def receive_notes(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    streamer_id = _int(str(data.get("streamer_id", "")))
    if streamer_id is None:
        await state.clear()
        await message.answer("Стример не найден. Откройте «📡 Мои стримеры» заново.")
        return
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await state.clear()
            await message.answer("Стример не найден — возможно, он уже удалён.")
            return
        try:
            svc.set_permission_notes(session, streamer, message.text or "")
        except svc.StreamerError as exc:
            await message.answer(f"⚠️ {exc}\nОтправьте другой текст или нажмите «✖️ Отмена».")
            return
    await state.clear()
    logger.info("Streamer permission notes updated: streamer_id=%s", streamer_id)
    view = get_streamer_card_view(app, streamer_id)
    if view is not None:
        await message.answer("✅ Заметки сохранены.\n\n" + view[0], reply_markup=view[1])


@router.message(StreamerEditStates.waiting_source, ~F.text.startswith("/"))
async def source_wrong_type(message: Message, app: AppContext) -> None:
    await message.answer(
        "Отправьте источник права текстом. Для отмены нажмите «✖️ Отмена».",
        reply_markup=cancel_keyboard("str:cancel"),
    )


@router.message(StreamerEditStates.waiting_notes, ~F.text.startswith("/"))
async def notes_wrong_type(message: Message, app: AppContext) -> None:
    await message.answer(
        "Отправьте заметку текстом. Для отмены нажмите «✖️ Отмена».",
        reply_markup=cancel_keyboard("str:cancel"),
    )


# ---------------------------------------------------------------------------
# Кнопки карточки
# ---------------------------------------------------------------------------


async def _refresh_card(callback: CallbackQuery, app: AppContext, streamer_id: int) -> None:
    view = get_streamer_card_view(app, streamer_id)
    if view is None:
        text, keyboard = get_streamers_view(app)
        await safe_edit(callback, text, keyboard)
    else:
        await safe_edit(callback, view[0], view[1])


@router.callback_query(F.data.startswith("str:togedit:"))
async def toggle_editing(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        value = svc.toggle_editing_allowed(session, streamer)
    logger.info("Streamer %s editing_allowed=%s", streamer_id, value)
    await _refresh_card(callback, app, streamer_id)
    await callback.answer(f"🎬 Монтаж: {'разрешён' if value else 'запрещён'}")


@router.callback_query(F.data.startswith("str:togred:"))
async def toggle_redistribution(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        value = svc.toggle_redistribution_allowed(session, streamer)
    logger.info("Streamer %s redistribution_allowed=%s", streamer_id, value)
    await _refresh_card(callback, app, streamer_id)
    await callback.answer(f"📢 Распространение: {'разрешено' if value else 'запрещено'}")


@router.callback_query(F.data.startswith("str:verify:"))
async def verify_streamer_permission(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    error: str | None = None
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        try:
            svc.verify_permission(session, streamer)
        except svc.StreamerError as exc:
            error = str(exc)
    if error:
        await callback.answer(short_alert(f"⚠️ {error}"), show_alert=True)
        return
    logger.info("Streamer %s permission verified", streamer_id)
    await _refresh_card(callback, app, streamer_id)
    await callback.answer("✅ Права подтверждены — загрузка видео и обработка разрешены")


@router.callback_query(F.data.startswith("str:rejectperm:"))
async def reject_streamer_permission(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        svc.reject_permission(session, streamer)
    logger.info("Streamer %s permission rejected", streamer_id)
    await _refresh_card(callback, app, streamer_id)
    await callback.answer("🚫 Права отклонены — обработка контента запрещена")


@router.callback_query(F.data.startswith("str:track:"))
async def toggle_tracking(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        new_value = not streamer.tracking_enabled
        svc.set_tracking_enabled(session, streamer, new_value)
    logger.info("Streamer %s tracking_enabled=%s", streamer_id, new_value)
    await _refresh_card(callback, app, streamer_id)
    await callback.answer("▶️ Отслеживание возобновлено" if new_value else "⏸ Отслеживание приостановлено")


@router.callback_query(F.data.startswith("str:del:"))
async def ask_delete_streamer(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример не найден.", show_alert=True)
            return
        view = StreamerView(
            id=streamer.id,
            username=streamer.username,
            channel_url=streamer.channel_url,
            language=streamer.language,
            tracking_enabled=streamer.tracking_enabled,
            permission_status=streamer.permission_status,
            created_at=streamer.created_at,
        )
    await safe_edit(callback, texts.streamer_delete_confirm_text(view), streamer_delete_confirm_keyboard(streamer_id))
    await callback.answer()


@router.callback_query(F.data.startswith("str:delconfirm:"))
async def delete_streamer(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    streamer_id = _int((callback.data or "").split(":")[-1])
    if streamer_id is None:
        await callback.answer("Стример не найден.", show_alert=True)
        return
    await state.clear()
    error: str | None = None
    with app.session() as session:
        streamer = svc.get_streamer(session, streamer_id)
        if streamer is None:
            await callback.answer("Стример уже удалён.", show_alert=True)
            return
        try:
            svc.delete_streamer(session, app.settings, streamer)
        except svc.StreamerError as exc:
            error = str(exc)
    if error:
        await callback.answer(short_alert(f"⚠️ {error}"), show_alert=True)
        return
    logger.info("Streamer %s deleted", streamer_id)
    text, keyboard = get_streamers_view(app)
    await safe_edit(callback, "🗑 Стример удалён.\n\n" + text, keyboard)
    await callback.answer("Стример удалён")


# ---------------------------------------------------------------------------
# Проверка Twitch вручную
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "str:poll")
async def poll_twitch(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    if not app.settings.twitch_configured:
        await callback.answer(
            "Twitch API не настроен: заполните TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET в .env "
            "и перезапустите бота. Загрузка разрешённых видео вручную работает и без Twitch API.",
            show_alert=True,
        )
        return
    await callback.answer("🔄 Проверяю Twitch…")
    result = await discover_twitch(app)
    logger.info(
        "Manual Twitch poll: checked=%s new=%s errors=%s",
        result.checked_streamers,
        result.new_items,
        len(result.errors),
    )
    text, keyboard = get_streamers_view(app)
    summary = texts.twitch_poll_summary(
        new_items=result.new_items,
        checked=result.checked_streamers,
        titles=result.new_titles,
        errors=result.errors,
    )
    await safe_edit(callback, summary + "\n\n" + text, keyboard)
