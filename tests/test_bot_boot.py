"""Интеграционный тест запуска бота против локального фальшивого Telegram Bot API.

Проверяет полный путь: конфигурация → миграции → long polling → проверка
владельца → главное меню → разделы → настройки → пауза/запуск → база данных.
Реальная сеть и настоящий токен не используются.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress

from sqlalchemy import select

from app.bot.builder import build_dispatcher, create_bot
from app.bot.keyboards import (
    MENU_BUTTONS,
    MENU_CONTROL,
    MENU_NEW_CLIPS,
    MENU_PUBLICATIONS,
    MENU_SETTINGS,
    MENU_STREAMERS,
)
from app.bot.main import bootstrap
from app.bot.texts import ACCESS_DENIED_CALLBACK, ACCESS_DENIED_MESSAGE
from app.models import User
from app.services.settings_service import get_setting
from app.services.system_service import is_running
from tests.conftest import OWNER_ID, STRANGER_ID, make_settings
from tests.fake_telegram import FakeTelegramServer


async def _wait_for(predicate, *, timeout: float = 8.0, description: str = "условие") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"Не дождались: {description} (таймаут {timeout} с)")


def _keyboard_labels(reply_markup: dict) -> list[str]:
    return [button["text"] for row in reply_markup["keyboard"] for button in row]


def _inline_callback_data(reply_markup: dict) -> list[str]:
    return [
        button["callback_data"]
        for row in reply_markup["inline_keyboard"]
        for button in row
        if "callback_data" in button
    ]


def test_bot_boot_and_owner_control_flow(tmp_path):
    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()

        settings = make_settings(tmp_path, telegram_api_base_url=base_url)
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)

        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        try:
            # 1. Бот запустился и начал long polling
            await _wait_for(
                lambda: "getUpdates" in server.methods(),
                description="запуск long polling",
            )
            assert not polling_task.done(), "polling завершился с ошибкой"

            # 2. Посторонний пользователь заблокирован и не попадает в базу
            server.push_message(STRANGER_ID, "/start", first_name="Чужой", username="stranger")
            await _wait_for(lambda: len(server.sent_messages) >= 1, description="отказ чужому")
            denied = server.sent_messages[0]
            assert denied["chat_id"] == STRANGER_ID
            assert denied["text"] == ACCESS_DENIED_MESSAGE
            assert "reply_markup" not in denied

            # 3. Владелец получает приветствие и главное меню
            server.push_message(OWNER_ID, "/start", first_name="Владелец", username="owner")
            await _wait_for(lambda: len(server.sent_messages) >= 2, description="ответ /start владельцу")
            welcome = server.sent_messages[1]
            assert welcome["chat_id"] == OWNER_ID
            assert "Добро пожаловать" in welcome["text"]
            assert _keyboard_labels(welcome["reply_markup"]) == list(MENU_BUTTONS)
            # В главном меню — только 4 основных раздела
            assert MENU_BUTTONS == (
                MENU_NEW_CLIPS,
                MENU_STREAMERS,
                MENU_PUBLICATIONS,
                MENU_SETTINGS,
            )

            with ctx.session() as session:
                users = session.scalars(select(User)).all()
                assert [user.telegram_id for user in users] == [OWNER_ID]
                assert is_running(session) is True

            # 4. /status показывает реальное состояние
            server.push_message(OWNER_ID, "/status")
            await _wait_for(lambda: len(server.sent_messages) >= 3, description="ответ /status")
            status_message = server.sent_messages[2]
            assert "Статус системы" in status_message["text"]
            assert "▶️ работает" in status_message["text"]
            assert "Стримеров на отслеживании: 0" in status_message["text"]

            # 5. Кнопка «Управление системой» открывает inline-панель
            server.push_message(OWNER_ID, MENU_CONTROL)
            await _wait_for(lambda: len(server.sent_messages) >= 4, description="раздел управления")
            control_message = server.sent_messages[3]
            assert "Управление системой" in control_message["text"]
            assert "▶️ работает" in control_message["text"]
            assert _inline_callback_data(control_message["reply_markup"]) == [
                "sys:pause",
                "sys:refresh",
            ]

            # 6. Чужая inline-кнопка не срабатывает
            server.push_callback(STRANGER_ID, "sys:pause", message_id=4242)
            await _wait_for(lambda: len(server.callback_answers) >= 1, description="отказ по callback")
            denied_callback = server.callback_answers[0]
            assert denied_callback["text"] == ACCESS_DENIED_CALLBACK
            assert denied_callback.get("show_alert") is True
            assert server.edited_messages == []
            with ctx.session() as session:
                assert is_running(session) is True

            # 7. Владелец ставит систему на паузу inline-кнопкой
            server.push_callback(OWNER_ID, "sys:pause", message_id=4242)
            await _wait_for(lambda: len(server.edited_messages) >= 1, description="пауза системы")
            paused_edit = server.edited_messages[0]
            assert "на паузе" in paused_edit["text"]
            assert _inline_callback_data(paused_edit["reply_markup"]) == ["sys:start", "sys:refresh"]
            await _wait_for(lambda: len(server.callback_answers) >= 2, description="ответ на паузу")
            assert "поставлена на паузу" in server.callback_answers[1]["text"]
            with ctx.session() as session:
                assert is_running(session) is False

            # 8. /start возобновляет работу и снова показывает меню
            server.push_message(OWNER_ID, "/start")
            await _wait_for(lambda: len(server.sent_messages) >= 5, description="возобновление /start")
            resume_message = server.sent_messages[4]
            assert "▶️ работает" in resume_message["text"]
            assert _keyboard_labels(resume_message["reply_markup"]) == list(MENU_BUTTONS)
            with ctx.session() as session:
                assert is_running(session) is True

            # 9. /settings и переключение настройки inline-кнопкой
            server.push_message(OWNER_ID, "/settings")
            await _wait_for(lambda: len(server.sent_messages) >= 6, description="раздел настроек")
            settings_message = server.sent_messages[5]
            assert "Настройки" in settings_message["text"]
            assert "Минимальная оценка: 60 из 100" in settings_message["text"]
            assert "settings:cycle:min_highlight_score" in _inline_callback_data(
                settings_message["reply_markup"]
            )

            server.push_callback(OWNER_ID, "settings:cycle:min_highlight_score", message_id=4243)
            await _wait_for(lambda: len(server.edited_messages) >= 2, description="изменение настройки")
            settings_edit = server.edited_messages[1]
            assert "Минимальная оценка: 70 из 100" in settings_edit["text"]
            await _wait_for(lambda: len(server.callback_answers) >= 3, description="ответ о сохранении")
            assert server.callback_answers[2]["text"] == "✅ Сохранено"
            with ctx.session() as session:
                assert get_setting(session, "min_highlight_score") == 70

            # 10. /stop останавливает систему
            server.push_message(OWNER_ID, "/stop")
            await _wait_for(lambda: len(server.sent_messages) >= 7, description="ответ /stop")
            stop_message = server.sent_messages[6]
            assert "Система остановлена" in stop_message["text"]
            with ctx.session() as session:
                assert is_running(session) is False

            # 11. Вложение без текста и неизвестная команда получают понятные ответы
            server.push_photo(OWNER_ID)
            await _wait_for(lambda: len(server.sent_messages) >= 8, description="ответ на файл")
            assert "откройте «📡 Мои стримеры»" in server.sent_messages[7]["text"]
            assert "Баннеры" in server.sent_messages[7]["text"]

            server.push_message(OWNER_ID, "/unknown")
            await _wait_for(lambda: len(server.sent_messages) >= 9, description="ответ на неизвестную команду")
            assert "Команда пока недоступна" in server.sent_messages[8]["text"]

            # 12. Никаких неожиданных методов Bot API и необработанных ошибок
            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())
