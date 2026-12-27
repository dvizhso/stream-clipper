"""Команды бота: /start, /stop, /status, /settings, /help, /cancel и неизвестные команды."""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot import texts
from app.bot.keyboards import main_menu_keyboard
from app.bot.views import get_settings_view, get_status_view
from app.context import AppContext
from app.services.system_service import set_running
from app.services.user_service import ensure_owner

logger = logging.getLogger(__name__)

router = Router(name="common")


@router.message(CommandStart())
async def cmd_start(message: Message, app: AppContext, state: FSMContext) -> None:
    """Открывает главное меню и возобновляет обработку."""
    await state.clear()
    user = message.from_user
    with app.session() as session:
        set_running(session, True)
        if user is not None:
            ensure_owner(session, user.id, user.username, user.first_name)
    logger.info("Owner opened the main menu; system is running")
    await message.answer(texts.welcome_text(is_running=True), reply_markup=main_menu_keyboard())


@router.message(Command("stop"))
async def cmd_stop(message: Message, app: AppContext, state: FSMContext) -> None:
    """Останавливает обработку новых задач."""
    await state.clear()
    with app.session() as session:
        set_running(session, False)
    logger.info("Owner paused the system with /stop")
    await message.answer(texts.stop_text(), reply_markup=main_menu_keyboard())


@router.message(Command("status"))
async def cmd_status(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(get_status_view(app), reply_markup=main_menu_keyboard())


@router.message(Command("settings"))
async def cmd_settings(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_settings_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("help"))
async def cmd_help(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(texts.help_text(), reply_markup=main_menu_keyboard())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, app: AppContext, state: FSMContext) -> None:
    """Отменяет любой незавершённый ввод и возвращает главное меню."""
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_menu_keyboard())
