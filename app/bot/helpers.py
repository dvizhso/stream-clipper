"""Вспомогательные функции обработчиков Telegram."""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

logger = logging.getLogger(__name__)

ALERT_MAX_CHARS = 200


def short_alert(text: str, limit: int = ALERT_MAX_CHARS) -> str:
    """Обрезает текст алерта под лимит answerCallbackQuery (200 символов)."""
    text = text or ""
    if len(text) <= limit:
        return text
    flat = text.replace("\n", " ").replace("\r", " ")
    cut = flat[: limit - 1].rstrip()
    return cut + "…"


async def safe_edit(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Редактирует сообщение под кнопкой, игнорируя «message is not modified»."""
    message = callback.message
    if not isinstance(message, Message):
        # Сообщение недоступно (например, слишком старое) — просто отвечаем на callback
        logger.debug("Callback message is inaccessible, skipping edit")
        return
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        logger.warning("Failed to edit Telegram message: %s", exc)
