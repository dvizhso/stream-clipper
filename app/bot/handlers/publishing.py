"""Публикации: подключение аккаунтов TikTok/Instagram/YouTube, переключение
активных аккаунтов и подтверждение публикаций."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import texts
from app.bot.helpers import safe_edit, short_alert
from app.bot.keyboards import (
    disconnect_confirm_keyboard,
    oauth_connect_keyboard,
    publication_clip_keyboard,
    publication_confirm_keyboard,
    publications_keyboard,
)
from app.bot.views import get_publications_view
from app.context import AppContext
from app.services import account_service, clip_service, metadata_service, oauth_service, publication_service
from app.services.publication_service import PLATFORM_NAMES, PublicationError
from app.services.system_service import is_running

logger = logging.getLogger(__name__)

router = Router(name="publishing")

_PLATFORMS = ("tiktok", "instagram", "youtube")
_MISSING = {
    "tiktok": "TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, TIKTOK_REDIRECT_URI",
    "instagram": "INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET, INSTAGRAM_REDIRECT_URI",
    "youtube": "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REDIRECT_URI",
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


def _platform_configured(app: AppContext, platform: str) -> bool:
    if platform == "tiktok":
        return app.settings.tiktok_configured
    if platform == "instagram":
        return app.settings.instagram_configured
    if platform == "youtube":
        return app.settings.youtube_configured
    return False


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
    if not _platform_configured(app, platform):
        await callback.answer(
            short_alert(texts.platform_not_configured_text(platform, _MISSING[platform])),
            show_alert=True,
        )
        return
    try:
        with app.session() as session:
            url = oauth_service.create_authorization_url(app.settings, session, platform)
    except oauth_service.OAuthError as exc:
        await callback.answer(short_alert(f"⚠️ {exc}"), show_alert=True)
        return
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось создать OAuth-ссылку для %s", platform)
        await callback.answer("Не удалось создать ссылку авторизации. Подробности в логе.", show_alert=True)
        return
    logger.info("OAuth authorization URL generated for platform=%s", platform)
    await callback.answer()
    await _send(callback, texts.oauth_connect_text(platform, url), oauth_connect_keyboard(platform, url))


@router.callback_query(F.data.startswith("pub:active:"))
async def set_active_account_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    """Переключение активного аккаунта платформы."""
    parts = _parts(callback)  # pub:active:<platform>:<account_id>
    platform = parts[2] if len(parts) > 2 else ""
    account_id = _int(parts[3] if len(parts) > 3 else None)
    await state.clear()
    if platform not in _PLATFORMS or account_id is None:
        await callback.answer("Некорректная команда.", show_alert=True)
        return
    error: str | None = None
    name: str | None = None
    with app.session() as session:
        try:
            account = account_service.set_active_account(session, platform, account_id)
            name = account.account_name
        except account_service.AccountError as exc:
            error = str(exc)
    if error:
        await callback.answer(short_alert(f"⚠️ {error}"), show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    logger.info("Active account switched: platform=%s account_id=%s", platform, account_id)
    text, keyboard = get_publications_view(app)
    await safe_edit(callback, f"⭐ Активный аккаунт {label}: {name or account_id}.\n\n" + text, keyboard)
    await callback.answer(f"Активный аккаунт {label}: {name or account_id}")


@router.callback_query(F.data.startswith("pub:disconnect:"))
async def ask_disconnect(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # pub:disconnect:<platform>[:<account_id>]
    platform = parts[2] if len(parts) > 2 else ""
    explicit_account_id = _int(parts[3]) if len(parts) > 3 else None
    await state.clear()
    if platform not in _PLATFORMS:
        await callback.answer("Неизвестная платформа.", show_alert=True)
        return
    if len(parts) > 3 and explicit_account_id is None:
        await callback.answer("Некорректная команда.", show_alert=True)
        return
    with app.session() as session:
        account = account_service.get_account(session, platform, explicit_account_id)
        if account is None and explicit_account_id is None:
            account = account_service.get_active_account(session, platform)
        account_name = account.account_name if account is not None else None
    if explicit_account_id is not None and account is None:
        await callback.answer("Аккаунт не найден. Обновите раздел «📤 Публикации».", show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    target = label if not account_name else f"{label} — {account_name}"
    text = (
        f"🔌 <b>Отключить аккаунт {target}?</b>\n\n"
        "Сохранённые токены будут удалены из базы, и публикации в этот аккаунт станут "
        "недоступны до повторного подключения. Остальные аккаунты платформы и уже "
        "опубликованные ролики сохранятся. Это действие нельзя отменить."
    )
    await safe_edit(
        callback,
        text,
        disconnect_confirm_keyboard(
            platform,
            account_id=explicit_account_id,
            account_name=account_name if explicit_account_id is not None else None,
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pub:disconnectdo:"))
async def disconnect_account_action(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # pub:disconnectdo:<platform>[:<account_id>]
    platform = parts[2] if len(parts) > 2 else ""
    explicit_account_id = _int(parts[3]) if len(parts) > 3 else None
    await state.clear()
    if platform not in _PLATFORMS or (len(parts) > 3 and explicit_account_id is None):
        await callback.answer("Некорректная команда.", show_alert=True)
        return
    with app.session() as session:
        account = account_service.get_account(session, platform, explicit_account_id)
        account_name = account.account_name if account is not None else None
        oauth_service.disconnect_account(session, platform, explicit_account_id)
    logger.info("Account disconnected: platform=%s account_id=%s", platform, explicit_account_id)
    label = PLATFORM_NAMES[platform]
    answer_text = f"Аккаунт {label} отключён"
    if account_name:
        answer_text += f": {account_name}"
    text, keyboard = get_publications_view(app)
    await safe_edit(callback, f"🔌 {answer_text}.\n\n" + text, keyboard)
    await callback.answer(answer_text)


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
    if view.clip_status != "approved" and not view.has_publications and view.clip_status not in (
        "saved_without_publishing",
        "ready_to_publish",
        "publishing",
        "publishing_failed",
        "published",
    ):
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
    parts = _parts(callback)  # pub:pick:<clip_id>:<platform>[:<account_id>]
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    platform = parts[3] if len(parts) > 3 else ""
    explicit_account_id = _int(parts[4]) if len(parts) > 4 else None
    if (
        clip_id is None
        or platform not in _PLATFORMS
        or (len(parts) > 4 and explicit_account_id is None)
    ):
        await callback.answer("Некорректная команда публикации.", show_alert=True)
        return
    with app.session() as session:
        view = publication_service.get_approved_clip_view(session, clip_id)
        paused = not is_running(session)
        clip = clip_service.get_clip(session, clip_id)
        caption = metadata_service.caption_for_clip(session, clip, platform) if clip else ""
        target_account = account_service.get_account(session, platform, explicit_account_id)
        target_name = target_account.account_name if target_account is not None else None
    if view is None:
        await callback.answer("Нарезка не найдена.", show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    if explicit_account_id is not None:
        option = next(
            (item for item in view.accounts_for(platform) if item.account_id == explicit_account_id),
            None,
        )
        if option is None:
            await callback.answer(
                "Аккаунт не найден или отключён. Вернитесь в «📤 Публикации» и обновите раздел.",
                show_alert=True,
            )
            return
        status = option.publication_status
        connected = option.connection_status == "connected"
        target_name = option.account_name
    else:
        status = view.status_for(platform)
        connected = view.connected_for(platform) and target_account is not None
    enabled = view.enabled_for(platform)
    account_suffix = f" (аккаунт {target_name})" if target_name else ""

    if status == "published":
        await callback.answer(
            f"Нарезка уже опубликована в {label}{account_suffix}.", show_alert=True
        )
        return
    if status == "pending":
        await callback.answer(
            f"Публикация в {label}{account_suffix} уже подтверждена и ожидает выполнения.",
            show_alert=True,
        )
        return
    if status == "publishing":
        await callback.answer(
            f"Публикация в {label}{account_suffix} уже выполняется.", show_alert=True
        )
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
        texts.publication_confirm_text(
            view,
            platform,
            caption,
            paused=paused,
            account_name=target_name,
            status=status,
        ),
        publication_confirm_keyboard(
            clip_id,
            platform,
            account_id=explicit_account_id if explicit_account_id is not None else None,
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pub:confirm:"))
async def confirm_publication(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    parts = _parts(callback)  # pub:confirm:<clip_id>:<platform>[:<account_id>]
    await state.clear()
    clip_id = _int(parts[2] if len(parts) > 2 else None)
    platform = parts[3] if len(parts) > 3 else ""
    explicit_account_id = _int(parts[4]) if len(parts) > 4 else None
    if (
        clip_id is None
        or platform not in _PLATFORMS
        or (len(parts) > 4 and explicit_account_id is None)
    ):
        await callback.answer("Некорректная команда публикации.", show_alert=True)
        return
    error: str | None = None
    account_name: str | None = None
    with app.session() as session:
        try:
            publication = publication_service.queue_publication(
                session, clip_id, platform, explicit_account_id
            )
            account_name = publication.account_name
        except PublicationError as exc:
            error = str(exc)
        paused = not is_running(session)
        view = publication_service.get_approved_clip_view(session, clip_id)
    if error:
        if view is not None:
            await safe_edit(
                callback, texts.publication_clip_text(view), publication_clip_keyboard(view)
            )
        await callback.answer(short_alert(f"⚠️ {error}"), show_alert=True)
        return
    label = PLATFORM_NAMES[platform]
    logger.info(
        "Publication confirmed by owner: clip_id=%s platform=%s account_id=%s",
        clip_id,
        platform,
        explicit_account_id,
    )
    if view is not None:
        await safe_edit(
            callback, texts.publication_clip_text(view), publication_clip_keyboard(view)
        )
    note = "✅ Публикация подтверждена и поставлена в очередь"
    if account_name:
        note += f" (аккаунт {account_name})"
    note += "."
    if paused:
        note += " Система на паузе — публикация начнётся после возобновления (/start)."
    await callback.answer(note)
