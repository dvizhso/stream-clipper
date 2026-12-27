"""Публикации: подключение аккаунтов TikTok/Instagram и подтверждение публикаций."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.helpers import safe_edit
from app.bot.keyboards import (
    disconnect_confirm_keyboard,
    oauth_connect_keyboard,
    publication_clip_keyboard,
    publication_confirm_keyboard,
    publications_keyboard,
)
from app.bot.views import get_publications_view
from app.context import AppContext
from app.services import clip_service, metadata_service, oauth_service, publication_service
from app.services.publication_service import PLATFORM_NAMES, PublicationError
from app.services.system_service import is_running

logger = logging.getLogger(__name__)

router = Router(name="publishing")

_PLATFORMS = ("tiktok", "instagram")
_MISSING = {
    "tiktok": "TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, TIKTOK_REDIRECT_URI",
    "instagram": "INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET, INSTAGRAM_REDIRECT_URI",
}
_PUBLISHABLE_CLIP_STATUSES = (
    "approved",
    "saved_without_publishing",
    "ready_to_publish",
    "publishing_failed",
    "published",
)


def _int(value: str | None) -> int | None:
    try:
        return int(value or "")
    except (TypeError, ValueError):
        return None


def _parts(callback: CallbackQuery) -> list[str]:
    return (callback.data or "").split(":")


async def _send(callback: CallbackQuery, text: str, keyboard=None) -> None:
    message = callback.message
    if isinstance(message, Message):
        await message.answer(text, reply_markup=keyboard)


# ---------------------------------------------------------------------------
# Раздел «📤 Публикации»
# ---------------------------------------------------------------------------


@router.message(Command("publications"))
async def cmd_publications(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_publications_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "pub:list")
async def show_publications(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_publications_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


# ---------------------------------------------------------------------------
# OAuth-подключение аккаунтов
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("pub:connect:"))
async def connect_account(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)
    platform = parts[2] if len(parts) > 2 else ""
    await state.clear()
    if platform not in _PLATFORMS:
        await callback.answer("Неизвестная платформа.", show_alert=True)
        return
    configured = (
        app.settings.tiktok_configured if platform == "tiktok" else app.settings.instagram_configured
    )
    if not configured:
        await callback.answer(
            texts.platform_not_configured_text(platform, _MISSING[platform]), show_alert=True
        )
        return
    try:
        with app.session() as session:
            url = oauth_service.create_authorization_url(app.settings, session, platform)
    except oauth_service.OAuthError as exc:
        await callback.answer(f"⚠️ {exc}", show_alert=True)
        return
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось создать OAuth-ссылку для %s", platform)
        await callback.answer("Не удалось создать ссылку авторизации. Подробности в логе.", show_alert=True)
        return
    logger.info("OAuth authorization URL generated for platform=%s", platform)
    await callback.answer()
    await _send(callback, texts.oauth_connect_text(platform, url), oauth_connect_keyboard(platform, url))


@router.callback_query(F.data.startswith("pub:disconnect:"))
async def ask_disconnect(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)
    platform = parts[2] if len(parts) > 2 else ""
    await state.clear()
    if platform not in _PLATFORMS:
        await callback.answer("Неизвестная платформа.", show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    text = (
        f"🔌 <b>Отключить аккаунт {label}?</b>\n\n"
        "Сохранённые токены будут удалены из базы, и публикации в этот аккаунт станут "
        "недоступны до повторного подключения. Уже опубликованные ролики и история публикаций "
        "сохранятся. Это действие нельзя отменить."
    )
    await safe_edit(callback, text, disconnect_confirm_keyboard(platform))
    await callback.answer()


@router.callback_query(F.data.startswith("pub:disconnectdo:"))
async def disconnect_account_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)
    platform = parts[2] if len(parts) > 2 else ""
    await state.clear()
    if platform not in _PLATFORMS:
        await callback.answer("Неизвестная платформа.", show_alert=True)
        return
    with app.session() as session:
        oauth_service.disconnect_account(session, platform)
    logger.info("Account disconnected: platform=%s", platform)
    text, keyboard = get_publications_view(app)
    await safe_edit(callback, f"🔌 Аккаунт {PLATFORM_NAMES[platform]} отключён.\n\n" + text, keyboard)
    await callback.answer(f"Аккаунт {PLATFORM_NAMES[platform]} отключён")


# ---------------------------------------------------------------------------
# Экран нарезки и подтверждение публикации
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("pub:clip:"))
async def open_publication_clip(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    clip_id = _int(_parts(callback)[-1])
    await state.clear()
    if clip_id is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    with app.session() as session:
        view = publication_service.get_approved_clip_view(session, clip_id)
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    if view.clip_status != "approved" and not any(
        status is not None for status in (view.tiktok_status, view.instagram_status)
    ) and view.clip_status not in ("saved_without_publishing", "ready_to_publish", "publishing", "publishing_failed", "published"):
        await callback.answer(
            "Сначала одобрите нарезку в разделе «🎬 Новые нарезки».", show_alert=True
        )
        return
    await safe_edit(
        callback, texts.publication_clip_text(view), publication_clip_keyboard(view)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pub:pick:"))
async def pick_platform(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # pub:pick:<clip_id>:<platform>
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    platform = parts[3] if len(parts) > 3 else ""
    if clip_id is None or platform not in _PLATFORMS:
        await callback.answer("Некорректная команда публикации.", show_alert=True)
        return
    with app.session() as session:
        view = publication_service.get_approved_clip_view(session, clip_id)
        paused = not is_running(session)
        clip = clip_service.get_clip(session, clip_id)
        caption = metadata_service.caption_for_clip(session, clip, platform) if clip else ""
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    status = view.tiktok_status if platform == "tiktok" else view.instagram_status
    enabled = view.tiktok_enabled if platform == "tiktok" else view.instagram_enabled
    connected = view.tiktok_connected if platform == "tiktok" else view.instagram_connected

    if status == "published":
        await callback.answer(f"Нарезка уже опубликована в {label}.", show_alert=True)
        return
    if status == "pending":
        await callback.answer(
            f"Публикация в {label} уже подтверждена и ожидает выполнения.", show_alert=True
        )
        return
    if status == "publishing":
        await callback.answer(f"Публикация в {label} уже выполняется.", show_alert=True)
        return
    if not enabled:
        await callback.answer(
            f"Публикация в {label} отключена. Включите её в разделе «⚙️ Настройки».",
            show_alert=True,
        )
        return
    if not connected:
        await callback.answer(
            f"Аккаунт {label} не подключён. Вернитесь в «📤 Публикации» и нажмите "
            f"«🔗 Подключить {label}».",
            show_alert=True,
        )
        return
    if view.clip_status not in _PUBLISHABLE_CLIP_STATUSES:
        await callback.answer(
            "Сначала одобрите нарезку в разделе «🎬 Новые нарезки».", show_alert=True
        )
        return

    await safe_edit(
        callback,
        texts.publication_confirm_text(view, platform, caption, paused=paused),
        publication_confirm_keyboard(clip_id, platform),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pub:confirm:"))
async def confirm_publication(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # pub:confirm:<clip_id>:<platform>
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    platform = parts[3] if len(parts) > 3 else ""
    if clip_id is None or platform not in _PLATFORMS:
        await callback.answer("Некорректная команда публикации.", show_alert=True)
        return
    error: str | None = None
    with app.session() as session:
        try:
            publication_service.queue_publication(session, clip_id, platform)
        except PublicationError as exc:
            error = str(exc)
        paused = not is_running(session)
        view = publication_service.get_approved_clip_view(session, clip_id)
    if error:
        if view is not None:
            await safe_edit(
                callback, texts.publication_clip_text(view), publication_clip_keyboard(view)
            )
        await callback.answer(f"⚠️ {error}", show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    logger.info("Publication confirmed by owner: clip_id=%s platform=%s", clip_id, platform)
    if view is not None:
        await safe_edit(
            callback, texts.publication_clip_text(view), publication_clip_keyboard(view)
        )
    note = "✅ Публикация подтверждена и поставлена в очередь."
    if paused:
        note += " Система на паузе — публикация начнётся после возобновления (/start)."
    await callback.answer(note)
