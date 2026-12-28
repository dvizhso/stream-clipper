"""Точка входа Telegram-бота Stream Clipper.

Запуск:
    python -m app.bot.main            — запустить бота (long polling), фоновый worker и OAuth-сервер
    python -m app.bot.main --check    — проверить конфигурацию и базу данных без запуска
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from aiogram.exceptions import TelegramAPIError
from aiogram.types import FSInputFile, MenuButtonWebApp, WebAppInfo
from pydantic import ValidationError

from app.bot.builder import build_dispatcher, create_bot
from app.context import AppContext
from app.publishing.callback_server import start_callback_server
from app.services.migrations import run_migrations
from app.services.system_service import get_state
from app.services.user_service import ensure_owner
from app.services.worker import Worker
from app.utils.config import Settings, describe_config_error, load_settings
from app.utils.logging import configure_logging, ensure_storage_dirs

logger = logging.getLogger(__name__)


def bootstrap(settings: Settings) -> AppContext:
    """Готовит папки, логи, базу данных и владельца. Не обращается к Telegram."""
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(
        storage_dir=settings.storage_dir,
        level=settings.log_level,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
    )
    run_migrations(settings.database_url)

    ctx = AppContext.create(settings)
    with ctx.session() as session:
        state = get_state(session)
        ensure_owner(session, settings.owner_telegram_id)
        is_running = bool(state.is_running)

    logger.info(
        "Bootstrap complete: database=%s, system=%s",
        settings.database_url,
        "running" if is_running else "paused",
    )
    return ctx


async def configure_mini_app_menu_button(bot, settings: Settings) -> bool:
    """Устанавливает кнопку меню Telegram WebApp, если задан публичный HTTPS-адрес."""
    entry_url = settings.mini_app_entry_url
    if not entry_url:
        logger.info(
            "MINI_APP_URL не задан: Mini App доступно локально по /app/, "
            "но кнопка меню в Telegram не устанавливается"
        )
        return False
    try:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="🎬 Панель", web_app=WebAppInfo(url=entry_url))
        )
    except TelegramAPIError as exc:
        logger.warning("Не удалось установить кнопку меню Mini App (%s): %s", entry_url, exc)
        return False
    logger.info("Кнопка меню Mini App установлена: %s", entry_url)
    return True


async def run(settings: Settings) -> None:
    """Запускает бота, фоновый worker и HTTP-сервер OAuth/Mini App до остановки процесса."""
    ctx = bootstrap(settings)
    bot = create_bot(settings)
    dp = build_dispatcher(ctx)

    async def notify_owner(text: str) -> None:
        await bot.send_message(settings.owner_telegram_id, text)

    async def notify_owner_video(path: Path, caption: str) -> None:
        """Автоматическая отправка готового смонтированного видео владельцу."""
        await bot.send_video(settings.owner_telegram_id, FSInputFile(path), caption=caption)

    worker = Worker(ctx, notifier=notify_owner, video_notifier=notify_owner_video)
    callback_runner = None
    try:
        me = await bot.get_me()
        logger.info("Telegram bot @%s (id=%s) is starting polling", me.username, me.id)
        callback_runner = await start_callback_server(ctx, video_sender=notify_owner_video)
        await configure_mini_app_menu_button(bot, settings)
        worker.start()
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
            handle_signals=True,
        )
    finally:
        await worker.stop()
        if callback_runner is not None:
            await callback_runner.cleanup()
        await bot.session.close()
        ctx.dispose()
        logger.info("Bot stopped")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    try:
        settings = load_settings()
    except ValidationError as exc:
        # Сообщение об ошибке конфигурации не содержит значений секретов
        print(describe_config_error(exc), file=sys.stderr)
        return 2

    if "--check" in args:
        ctx = bootstrap(settings)
        with ctx.session() as session:
            get_state(session)
        ctx.dispose()
        print("✅ Проверка конфигурации и базы данных прошла успешно. Бот готов к запуску.")
        return 0

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
