"""Локальный фальшивый Telegram Bot API для интеграционного теста запуска бота.

Сервер реализует только те методы, которые нужны aiogram для long polling
и ответов на сообщения/кнопки. Он позволяет проверить полный путь «обновление
Telegram → middleware → обработчик → ответ бота → база данных» без реальной
сети и без настоящего токена.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from aiohttp import web


class FakeTelegramServer:
    BOT_ID = 999000111
    BOT_USERNAME = "stream_clipper_test_bot"

    def __init__(self, token: str) -> None:
        self.token = token
        self.updates: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_messages: list[dict[str, Any]] = []
        self.callback_answers: list[dict[str, Any]] = []
        self.unknown_methods: list[str] = []

        self._next_message_id = 5000
        self._next_update_id = 0

        self._app = web.Application()
        self._app.router.add_route("*", "/bot{token}/{method}", self._handle)
        self._runner: web.AppRunner | None = None

        self.base_url = ""

    # ------------------------------------------------------------------
    # Жизненный цикл
    # ------------------------------------------------------------------

    async def start(self) -> str:
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.base_url = f"http://127.0.0.1:{port}"
        return self.base_url

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ------------------------------------------------------------------
    # Вспомогательные методы для тестов
    # ------------------------------------------------------------------

    def methods(self) -> list[str]:
        return [method for method, _ in self.requests]

    def _bot_user(self) -> dict[str, Any]:
        return {
            "id": self.BOT_ID,
            "is_bot": True,
            "first_name": "Stream Clipper Test",
            "username": self.BOT_USERNAME,
        }

    def _bot_full_info(self) -> dict[str, Any]:
        """Ответ getMe в формате актуального Bot API (включая расширенные поля)."""
        info = self._bot_user()
        info.update(
            {
                "can_join_groups": True,
                "can_read_all_group_messages": False,
                "supports_guest_queries": False,
                "supports_inline_queries": False,
                "needs_inline_query_location": False,
                "can_connect_to_business": False,
                "has_main_web_app": False,
                "has_topics_enabled": False,
                "allows_users_to_create_topics": False,
                "has_topic_sidebar": False,
                "can_manage_bots": False,
                "supports_join_request_queries": False,
            }
        )
        return info

    @staticmethod
    def _sender(user_id: int, first_name: str, username: str | None) -> dict[str, Any]:
        sender: dict[str, Any] = {"id": user_id, "is_bot": False, "first_name": first_name}
        if username:
            sender["username"] = username
        return sender

    def _bot_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: Any = None,
        message_id: int | None = None,
    ) -> dict[str, Any]:
        if message_id is None:
            self._next_message_id += 1
            message_id = self._next_message_id
        message: dict[str, Any] = {
            "message_id": message_id,
            "date": int(time.time()),
            "chat": {"id": int(chat_id), "type": "private"},
            "from": self._bot_user(),
            "text": text,
        }
        if reply_markup is not None:
            message["reply_markup"] = reply_markup
        return message

    def _enqueue(self, payload: dict[str, Any]) -> int:
        self._next_update_id += 1
        update = {"update_id": self._next_update_id, **payload}
        self.updates.put_nowait(update)
        return self._next_update_id

    def push_message(
        self,
        user_id: int,
        text: str,
        *,
        first_name: str = "Пользователь",
        username: str | None = None,
    ) -> int:
        """Добавляет входящее текстовое сообщение от пользователя."""
        self._next_message_id += 1
        message: dict[str, Any] = {
            "message_id": self._next_message_id,
            "date": int(time.time()),
            "chat": {"id": user_id, "type": "private"},
            "from": self._sender(user_id, first_name, username),
            "text": text,
        }
        if text.startswith("/"):
            command = text.split()[0]
            message["entities"] = [
                {"type": "bot_command", "offset": 0, "length": len(command)}
            ]
        return self._enqueue({"message": message})

    def push_photo(self, user_id: int) -> int:
        """Добавляет входящее сообщение с картинкой (без текста)."""
        self._next_message_id += 1
        message = {
            "message_id": self._next_message_id,
            "date": int(time.time()),
            "chat": {"id": user_id, "type": "private"},
            "from": self._sender(user_id, "Пользователь", None),
            "photo": [
                {
                    "file_id": "test-photo-file-id",
                    "file_unique_id": "test-photo-unique-id",
                    "width": 1280,
                    "height": 720,
                }
            ],
        }
        return self._enqueue({"message": message})

    def push_callback(
        self,
        user_id: int,
        data: str,
        *,
        message_id: int,
        chat_id: int | None = None,
        first_name: str = "Пользователь",
        username: str | None = None,
    ) -> int:
        """Добавляет нажатие inline-кнопки."""
        message = {
            "message_id": message_id,
            "date": int(time.time()),
            "chat": {"id": chat_id or user_id, "type": "private"},
            "from": self._bot_user(),
            "text": "Панель управления",
        }
        callback = {
            "id": f"callback-{self._next_update_id + 1}",
            "from": self._sender(user_id, first_name, username),
            "chat_instance": "test-chat-instance",
            "data": data,
            "message": message,
        }
        return self._enqueue({"callback_query": callback})

    # ------------------------------------------------------------------
    # Обработка запросов Bot API
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_form(post: Any) -> dict[str, Any]:
        """Приводит поля multipart-формы к тем же типам, что и в JSON-запросе."""
        data: dict[str, Any] = {
            key: value for key, value in post.items() if isinstance(value, str)
        }
        for key in ("chat_id", "message_id", "update_id", "offset", "limit", "timeout"):
            if key in data:
                try:
                    data[key] = int(data[key])
                except (TypeError, ValueError):
                    pass
        if isinstance(data.get("reply_markup"), str):
            try:
                data["reply_markup"] = json.loads(data["reply_markup"])
            except json.JSONDecodeError:
                pass
        if "show_alert" in data:
            data["show_alert"] = str(data["show_alert"]).lower() in ("1", "true", "yes")
        return data

    async def _take_updates(self) -> list[dict[str, Any]]:
        updates: list[dict[str, Any]] = []
        while len(updates) < 100:
            try:
                updates.append(self.updates.get_nowait())
            except asyncio.QueueEmpty:
                break
        if not updates:
            # Небольшая пауза, чтобы long polling не крутился вхолостую
            await asyncio.sleep(0.02)
        return updates

    async def _handle(self, request: web.Request) -> web.Response:
        token = request.match_info["token"]
        method = request.match_info["method"]
        if token != self.token:
            return web.json_response(
                {"ok": False, "error_code": 401, "description": "Unauthorized"}, status=401
            )

        content_type = (request.content_type or "").lower()
        if "json" in content_type:
            data: dict[str, Any] = {}
            body = await request.text()
            if body:
                try:
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        data = parsed
                except json.JSONDecodeError:
                    data = {}
        else:
            # aiogram 3 отправляет методы Bot API в формате multipart/form-data
            data = self._normalize_form(await request.post())

        self.requests.append((method, data))

        if method == "getMe":
            return web.json_response({"ok": True, "result": self._bot_full_info()})
        if method == "deleteWebhook":
            return web.json_response({"ok": True, "result": True})
        if method == "getUpdates":
            return web.json_response({"ok": True, "result": await self._take_updates()})
        if method == "sendMessage":
            self.sent_messages.append(data)
            message = self._bot_message(
                chat_id=data.get("chat_id", 0),
                text=data.get("text", ""),
                reply_markup=data.get("reply_markup"),
            )
            return web.json_response({"ok": True, "result": message})
        if method == "editMessageText":
            self.edited_messages.append(data)
            message = self._bot_message(
                chat_id=data.get("chat_id", 0),
                text=data.get("text", ""),
                reply_markup=data.get("reply_markup"),
                message_id=data.get("message_id"),
            )
            return web.json_response({"ok": True, "result": message})
        if method == "answerCallbackQuery":
            self.callback_answers.append(data)
            return web.json_response({"ok": True, "result": True})

        self.unknown_methods.append(method)
        return web.json_response(
            {"ok": False, "error_code": 404, "description": f"Not Found: method {method}"},
            status=404,
        )
