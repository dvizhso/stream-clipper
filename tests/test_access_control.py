"""Модульные тесты проверки доступа владельца (без сети)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as TelegramUser

from app.bot.middlewares import OwnerOnlyMiddleware
from app.bot.texts import ACCESS_DENIED_CALLBACK, ACCESS_DENIED_MESSAGE
from tests.conftest import OWNER_ID, STRANGER_ID


class RecordingBot:
    """Мини-заглушка Bot: записывает вызовы API и возвращает простые ответы."""

    def __init__(self) -> None:
        self.id = 999000111
        self.default = DefaultBotProperties(parse_mode=ParseMode.HTML)
        self.methods: list = []

    async def __call__(self, method, *args, **kwargs):
        self.methods.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=100,
                date=datetime.now(timezone.utc),
                chat=Chat(id=int(method.chat_id), type="private"),
                text=method.text or "",
            )
        return True


def _message(user_id: int, text: str, bot: RecordingBot) -> Message:
    return Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=TelegramUser(id=user_id, is_bot=False, first_name="Тест", username="tester"),
        text=text,
    ).as_(bot)


def test_owner_is_allowed_and_stranger_is_blocked():
    async def scenario():
        middleware = OwnerOnlyMiddleware(OWNER_ID)
        bot = RecordingBot()
        handled: list[int] = []

        async def handler(event, data):
            handled.append(event.from_user.id)
            return "handled"

        # Чужой пользователь: обработчик не вызывается, приходит отказ
        result = await middleware(handler, _message(STRANGER_ID, "/start", bot), {})
        assert result is None
        assert handled == []
        assert len(bot.methods) == 1
        assert isinstance(bot.methods[0], SendMessage)
        assert bot.methods[0].text == ACCESS_DENIED_MESSAGE
        assert bot.methods[0].chat_id == STRANGER_ID

        # Владелец: обработчик вызывается
        result = await middleware(handler, _message(OWNER_ID, "/start", bot), {})
        assert result == "handled"
        assert handled == [OWNER_ID]

    asyncio.run(scenario())


def test_stranger_callback_is_blocked_with_alert():
    async def scenario():
        middleware = OwnerOnlyMiddleware(OWNER_ID)
        bot = RecordingBot()
        handled: list[str] = []

        async def handler(event, data):
            handled.append("called")
            return "handled"

        base_message = _message(OWNER_ID, "Панель", bot)
        callback = CallbackQuery(
            id="cb-1",
            from_user=TelegramUser(id=STRANGER_ID, is_bot=False, first_name="Чужой"),
            chat_instance="chat-instance",
            data="sys:pause",
            message=base_message,
        ).as_(bot)

        result = await middleware(handler, callback, {})
        assert result is None
        assert handled == []
        assert len(bot.methods) == 1
        answer_call = bot.methods[0]
        assert getattr(answer_call, "text", None) == ACCESS_DENIED_CALLBACK
        assert getattr(answer_call, "show_alert", False) is True

    asyncio.run(scenario())
