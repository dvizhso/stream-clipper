"""Сборка экземпляра бота и диспетчера."""

from __future__ import annotations

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot.handlers import actions, banners, common, fallback, publishing, review, sections, streamers, upload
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

    Порядок важен:
    1. команды и кнопки главного меню (всегда сбрасывают незавершённый ввод);
    2. inline-действия разделов;
    3. пошаговые сценарии (FSM): стримеры, загрузка видео, баннеры, нарезки, публикации;
    4. fallback-роутер (неизвестные команды и сообщения), который отвечает на всё остальное.
    """
    dp = Dispatcher(storage=MemoryStorage())
    dp["app"] = ctx

    owner_guard = OwnerOnlyMiddleware(ctx.settings.owner_telegram_id)
    dp.message.outer_middleware.register(owner_guard)
    dp.callback_query.outer_middleware.register(owner_guard)

    for router in (
        common.router,
        sections.router,
        actions.router,
        settings_handlers.router,
        streamers.router,
        upload.router,
        banners.router,
        review.router,
        publishing.router,
        fallback.router,
    ):
        _attach_router(dp, router)
    return dp


def _attach_router(dp: Dispatcher, router: Router) -> None:
    """Подключает модульный роутер к диспетчеру, отвязывая его от прежнего.

    Роутеры обработчиков создаются на уровне модулей (декораторы выполняются при
    импорте), а aiogram разрешает роутеру иметь только одного родителя. При
    обычном запуске диспетчер один, но тесты и повторная сборка создают новый
    Dispatcher в том же процессе — поэтому сначала отвязываем роутер от старого.
    """
    previous = router.parent_router
    if previous is not None:
        if router in previous.sub_routers:
            previous.sub_routers.remove(router)
        # Публичного метода отвязки в aiogram нет; setter parent_router
        # запрещает повторное подключение, поэтому сбрасываем ссылку напрямую.
        router._parent_router = None
    dp.include_router(router)
