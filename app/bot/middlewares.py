"""Проверка доступа: только владелец может пользоваться ботом."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.bot import texts

logger = logging.getLogger(__name__)


class OwnerOnlyMiddleware(BaseMiddleware):
    """Пропускает дальше только события от Telegram ID владельца.

    Все остальные пользователи получают отказ на русском языке и не могут
    просматривать данные, менять настройки или запускать действия.
    """

    def __init__(self, owner_telegram_id: int) -> None:
        self.owner_telegram_id = int(owner_telegram_id)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is not None and user.id == self.owner_telegram_id:
            return await handler(event, data)

        user_id = getattr(user, "id", None)
        logger.warning("Access denied for telegram_id=%s", user_id)

        if isinstance(event, CallbackQuery):
            await event.answer(texts.ACCESS_DENIED_CALLBACK, show_alert=True)
            return None
        if isinstance(event, Message):
            await event.answer(texts.access_denied_text())
            return None

        # Любые прочие события без from_user (например, служебные) игнорируем
        return None
