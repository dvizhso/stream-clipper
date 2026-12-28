"""Проверка нарезок: просмотр видео, правка границ и оформления, одобрение, метаданные."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy import select

from app.bot import texts
from app.bot.helpers import safe_edit, short_alert
from app.bot.keyboards import cancel_keyboard
from app.bot.views import (
    get_clip_banner_select_view,
    get_clip_card,
    get_clip_metadata_view,
    get_clips_view,
)
from app.context import AppContext
from app.models import ClipEvent
from app.services import clip_service, content_service, metadata_service
from app.services.storage import storage_path

logger = logging.getLogger(__name__)

router = Router(name="review")

VIDEO_STATUSES = (
    "ready_for_review",
    "approved",
    "saved_without_publishing",
    "ready_to_publish",
    "publishing",
    "publishing_failed",
    "published",
)
REVIEW_STATUSES = ("ready_for_review", "awaiting_approval")


class MetaEditStates(StatesGroup):
    waiting_description = State()
    waiting_hashtags = State()


def _int(value: str | None) -> int | None:
    try:
        return int(value or "")
    except (TypeError, ValueError):
        return None


def _parts(callback: CallbackQuery) -> list[str]:
    return (callback.data or "").split(":")


async def _send_card(callback: CallbackQuery, app: AppContext, clip_id: int) -> None:
    """Отправляет карточку нарезки новым сообщением (с видео, если оно готово)."""
    card = get_clip_card(app, clip_id)
    message = callback.message
    if card is None:
        if isinstance(message, Message):
            await message.answer("Нарезка не найдена — возможно, она была удалена.")
        return
    if not isinstance(message, Message):
        return
    detail = card.detail
    if detail.file_path and detail.status in VIDEO_STATUSES:
        try:
            path = storage_path(app.settings, detail.file_path)
        except Exception:  # noqa: BLE001
            path = None
        if path is not None and path.exists():
            try:
                await message.answer_video(
                    FSInputFile(path), caption=texts.clip_video_caption(detail)
                )
            except TelegramAPIError as exc:
                logger.warning("Не удалось отправить видео нарезки #%s: %s", clip_id, exc)
    await message.answer(card.text, reply_markup=card.keyboard)


@router.callback_query(F.data == "clip:new")
async def send_new_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    """Кнопка «🎬 Новое видео»: присылает следующую готовую нарезку на проверку."""
    await state.clear()
    with app.session() as session:
        pending = content_service.list_pending_clips(session, limit=50)
        if not pending:
            await callback.answer(
                "Пока нет новых нарезок. Отправьте видео боту в чат — запустится авто-монтаж.",
                show_alert=True,
            )
            return
        pending_ids = [clip.id for clip in pending]
        served = set(
            session.scalars(
                select(ClipEvent.clip_id).where(
                    ClipEvent.action == "review_requested",
                    ClipEvent.clip_id.in_(pending_ids),
                )
            ).all()
        )
        # Сначала — самая свежая нарезка, которую ещё не присылали по этой кнопке;
        # когда все показаны, начинаем круг заново с самой свежей.
        target_id = next((clip.id for clip in pending if clip.id not in served), pending[0].id)
        clip_service.add_event(session, target_id, "review_requested")
    await callback.answer("🎬 Новая нарезка")
    await _send_card(callback, app, target_id)


@router.callback_query(F.data.startswith("clip:open:"))
async def open_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await callback.answer()
    await _send_card(callback, app, clip_id)


@router.callback_query(F.data.startswith("clip:card:"))
async def show_clip_card(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    card = get_clip_card(app, clip_id)
    if card is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await safe_edit(callback, card.text, card.keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("clip:refresh:"))
async def refresh_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    card = get_clip_card(app, clip_id)
    if card is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    detail = card.detail
    if detail.file_path and detail.status in REVIEW_STATUSES:
        # После пересборки в карточке может быть старое видео — присылаем новое
        await callback.answer("🔄 Карточка обновлена")
        await _send_card(callback, app, clip_id)
        return
    await safe_edit(callback, card.text, card.keyboard)
    await callback.answer("🔄 Карточка обновлена")


# ---------------------------------------------------------------------------
# Решения владельца
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("clip:approve:"))
async def approve_clip_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.approve_clip(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s approved", clip_id)
    card = get_clip_card(app, clip_id)
    if card is not None:
        await safe_edit(callback, card.text, card.keyboard)
    await callback.answer("✅ Нарезка одобрена — теперь её можно опубликовать")


@router.callback_query(F.data.startswith("clip:reject:"))
async def ask_reject_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    card = get_clip_card(app, clip_id)
    if card is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    if card.detail.status not in (*REVIEW_STATUSES, "approved"):
        await callback.answer("Эту нарезку уже нельзя отклонить.", show_alert=True)
        return
    from app.bot.keyboards import clip_reject_confirm_keyboard

    await safe_edit(
        callback, texts.clip_reject_confirm_text(card.detail), clip_reject_confirm_keyboard(clip_id)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("clip:rejectconfirm:"))
async def reject_clip_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.reject_clip(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s rejected", clip_id)
    card = get_clip_card(app, clip_id)
    if card is not None:
        await safe_edit(callback, card.text, card.keyboard)
    await callback.answer("❌ Нарезка отклонена")


@router.callback_query(F.data.startswith("clip:save:"))
async def save_clip_without_publishing(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.save_without_publishing(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s saved without publishing", clip_id)
    card = get_clip_card(app, clip_id)
    if card is not None:
        await safe_edit(callback, card.text, card.keyboard)
    await callback.answer("💾 Нарезка сохранена без публикации")


@router.callback_query(F.data.startswith("clip:retry:"))
async def retry_clip_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.retry_clip(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s render retry requested", clip_id)
    card = get_clip_card(app, clip_id)
    if card is not None:
        await safe_edit(callback, card.text, card.keyboard)
    await callback.answer("🔁 Сборка поставлена в очередь")


# ---------------------------------------------------------------------------
# Правка границ и оформления
# ---------------------------------------------------------------------------


async def _after_change(callback: CallbackQuery, app: AppContext, clip_id: int, note: str) -> None:
    card = get_clip_card(app, clip_id)
    if card is not None:
        await safe_edit(callback, card.text, card.keyboard)
    else:
        text, keyboard = get_clips_view(app)
        await safe_edit(callback, text, keyboard)
    await callback.answer(note)


@router.callback_query(F.data.startswith("clip:trim:"))
async def trim_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # clip:trim:<id>:<start|end>:<delta>
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    edge = parts[3] if len(parts) > 3 else ""
    delta = _int(parts[4] if len(parts) > 4 else None)
    if clip_id is None or edge not in ("start", "end") or delta is None:
        await callback.answer("Некорректная команда изменения границ.", show_alert=True)
        return
    try:
        with app.session() as session:
            if edge == "start":
                clip_service.adjust_start(session, clip_id, float(delta))
            else:
                clip_service.adjust_end(session, clip_id, float(delta))
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s trimmed: %s %+s", clip_id, edge, delta)
    await _after_change(
        callback,
        app,
        clip_id,
        "✂️ Границы изменены — сборка поставлена в очередь",
    )


@router.callback_query(F.data.startswith("clip:crop:"))
async def cycle_crop(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            value = clip_service.cycle_crop_template(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s crop_template=%s", clip_id, value)
    label = texts.CROP_TEMPLATE_NAMES.get(value, value)
    await _after_change(callback, app, clip_id, f"📐 Кадрирование: {label}. Сборка в очереди")


@router.callback_query(F.data.startswith("clip:subs:"))
async def toggle_subs(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            enabled = clip_service.toggle_subtitles(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s subtitles=%s", clip_id, enabled)
    await _after_change(
        callback, app, clip_id, f"💬 Субтитры: {'включены' if enabled else 'выключены'}. Сборка в очереди"
    )


@router.callback_query(F.data.startswith("clip:style:"))
async def cycle_style(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            value = clip_service.cycle_subtitle_style(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s subtitle_style=%s", clip_id, value)
    label = texts.SUBTITLE_STYLE_NAMES.get(value, value)
    await _after_change(callback, app, clip_id, f"🎨 Стиль субтитров: {label}. Сборка в очереди")


@router.callback_query(F.data.startswith("clip:banner:"))
async def open_banner_select(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    view = get_clip_banner_select_view(app, clip_id)
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    if not view.detail.editable:
        await callback.answer(
            "Баннер можно изменить только до одобрения нарезки.", show_alert=True
        )
        return
    await safe_edit(callback, view.text, view.keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("clip:bannerset:"))
async def set_clip_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # clip:bannerset:<clip_id>:<banner_id>
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    banner_id = _int(parts[3] if len(parts) > 3 else None)
    if clip_id is None or banner_id is None:
        await callback.answer("Некорректная команда.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.set_banner(session, clip_id, banner_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s banner set to %s", clip_id, banner_id)
    view = get_clip_banner_select_view(app, clip_id)
    if view is not None:
        await safe_edit(callback, view.text, view.keyboard)
    await callback.answer("🖼 Баннер выбран — сборка поставлена в очередь")


@router.callback_query(F.data.startswith("clip:bannerplace:"))
async def cycle_clip_banner_placement(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            value = clip_service.cycle_banner_placement(session, clip_id)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s banner_placement=%s", clip_id, value)
    view = get_clip_banner_select_view(app, clip_id)
    if view is not None:
        await safe_edit(callback, view.text, view.keyboard)
    label = texts.BANNER_PLACEMENT_LABELS.get(value, value)
    await callback.answer(f"📍 Размещение: {label}. Сборка в очереди")


@router.callback_query(F.data.startswith("clip:banneroff:"))
async def remove_clip_banner(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            clip_service.set_banner(session, clip_id, None)
    except clip_service.ClipError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    logger.info("Clip %s banner removed", clip_id)
    view = get_clip_banner_select_view(app, clip_id)
    if view is not None:
        await safe_edit(callback, view.text, view.keyboard)
    await callback.answer("🚫 Баннер убран — сборка поставлена в очередь")


# ---------------------------------------------------------------------------
# Описание и хэштеги
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("clip:meta:"))
async def open_metadata(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    view = get_clip_metadata_view(app, clip_id)
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await safe_edit(callback, view.text, view.keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("clip:metacancel:"))
async def cancel_metadata_edit(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    view = get_clip_metadata_view(app, clip_id)
    if view is not None:
        await safe_edit(callback, view.text, view.keyboard)
    await callback.answer("Изменение отменено")


@router.callback_query(F.data.startswith("clip:metacycle:"))
async def cycle_clip_description(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    try:
        with app.session() as session:
            metadata_service.cycle_description(session, clip_id)
    except metadata_service.MetadataError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    view = get_clip_metadata_view(app, clip_id)
    if view is not None:
        await safe_edit(callback, view.text, view.keyboard)
    await callback.answer("🔄 Выбран другой вариант описания")


@router.callback_query(F.data.startswith("clip:metagen:"))
async def regenerate_clip_metadata(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    with app.session() as session:
        from app.services.settings_service import get_all_settings

        values = get_all_settings(session)
        metadata_service.ensure_metadata_for_clip(
            session,
            clip_id,
            auto_description=bool(values["auto_description"]),
            auto_hashtags=bool(values["auto_hashtags"]),
            force=True,
        )
        clip_service.add_event(session, clip_id, "metadata_regenerated")
    view = get_clip_metadata_view(app, clip_id)
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await safe_edit(callback, view.text, view.keyboard)
    await callback.answer("♻️ Описание и хэштеги созданы заново (ручной текст заменён)")


@router.callback_query(F.data.startswith("clip:metadesc:"))
async def ask_description(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await state.set_state(MetaEditStates.waiting_description)
    await state.update_data(clip_id=clip_id)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await message.answer(
            f"✏️ <b>Новое описание — нарезка #{clip_id}</b>\n\n"
            "Отправьте текст описания одним сообщением (до 2000 символов). Прежнее описание "
            "сохранится как запасной вариант.\n\nДля отмены нажмите кнопку ниже.",
            reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}"),
        )


@router.callback_query(F.data.startswith("clip:metatags:"))
async def ask_hashtags(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    await state.set_state(MetaEditStates.waiting_hashtags)
    await state.update_data(clip_id=clip_id)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await message.answer(
            f"#️⃣ <b>Хэштеги — нарезка #{clip_id}</b>\n\n"
            "Отправьте хэштеги через пробел или запятую, можно без символа «#» (максимум 15). "
            "Например: <code>twitch funny clips streamer</code>\n\nДля отмены нажмите кнопку ниже.",
            reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}"),
        )


@router.message(MetaEditStates.waiting_description, F.text, ~F.text.startswith("/"))
async def save_description(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    clip_id = _int(str(data.get("clip_id", "")))
    if clip_id is None:
        await state.clear()
        await message.answer("Нарезка не найдена. Откройте «🎬 Новые нарезки» заново.")
        return
    try:
        with app.session() as session:
            metadata_service.set_description(session, clip_id, message.text or "")
            clip_service.add_event(session, clip_id, "description_edited")
    except metadata_service.MetadataError as exc:
        await message.answer(
            f"⚠️ {exc}\nОтправьте другой текст или нажмите «✖️ Отмена».",
            reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}"),
        )
        return
    await state.clear()
    logger.info("Clip %s description edited", clip_id)
    view = get_clip_metadata_view(app, clip_id)
    if view is not None:
        await message.answer("✅ Описание сохранено.\n\n" + view.text, reply_markup=view.keyboard)


@router.message(MetaEditStates.waiting_hashtags, F.text, ~F.text.startswith("/"))
async def save_hashtags(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    clip_id = _int(str(data.get("clip_id", "")))
    if clip_id is None:
        await state.clear()
        await message.answer("Нарезка не найдена. Откройте «🎬 Новые нарезки» заново.")
        return
    try:
        with app.session() as session:
            metadata_service.set_hashtags(session, clip_id, message.text or "")
            clip_service.add_event(session, clip_id, "hashtags_edited")
    except metadata_service.MetadataError as exc:
        await message.answer(
            f"⚠️ {exc}\nОтправьте другой список или нажмите «✖️ Отмена».",
            reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}"),
        )
        return
    await state.clear()
    logger.info("Clip %s hashtags edited", clip_id)
    view = get_clip_metadata_view(app, clip_id)
    if view is not None:
        await message.answer("✅ Хэштеги сохранены.\n\n" + view.text, reply_markup=view.keyboard)


@router.message(MetaEditStates.waiting_description, ~F.text.startswith("/"))
async def description_wrong_type(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    clip_id = _int(str(data.get("clip_id", "")))
    await message.answer(
        "Отправьте описание текстом одним сообщением.",
        reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}") if clip_id else None,
    )


@router.message(MetaEditStates.waiting_hashtags, ~F.text.startswith("/"))
async def hashtags_wrong_type(message: Message, app: AppContext, state: FSMContext) -> None:
    data = await state.get_data()
    clip_id = _int(str(data.get("clip_id", "")))
    await message.answer(
        "Отправьте хэштеги текстом, например: twitch funny clips.",
        reply_markup=cancel_keyboard(f"clip:metacancel:{clip_id}") if clip_id else None,
    )
