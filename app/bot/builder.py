"""Сборка экземпляра бота и диспетчера."""

from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode

from app.bot.handlers import actions, common, fallback, sections
from app.bot.handlers import settings as settings_handlers
from app.bot.middlewares import OwnerOnlyMiddleware
from app.context import AppContext
from app.utils.config import Settings


def create_bot(settings: Settings) -> Bot:
    """Создаёт бота. Для тестов можно указать собственный адрес Bot API."""
    session: AiohttpSession | None = None
    if settings.telegram_api_base_url:
        session = AiohttpSession(
            api=TelegramAPIServer.from_base(settings.telegram_api_base_url)
        )
    return Bot(
        token=settings.bot_token.get_secret_value(),
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )


def build_dispatcher(ctx: AppContext) -> Dispatcher:
    """Регистрирует middleware доступа и все обработчики.

    Порядок важен: обработчики разделов и команд идут раньше fallback-роутера,
    который отвечает на всё остальное.
    """
    dp = Dispatcher()
    dp["app"] = ctx

    owner_guard = OwnerOnlyMiddleware(ctx.settings.owner_telegram_id)
    dp.message.outer_middleware.register(owner_guard)
    dp.callback_query.outer_middleware.register(owner_guard)

    dp.include_router(common.router)
    dp.include_router(sections.router)
    dp.include_router(actions.router)
    dp.include_router(settings_handlers.router)
    dp.include_router(fallback.router)
    return dp
