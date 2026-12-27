"""Ответы на неизвестные команды, текст и вложения."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import Message

from app.bot import texts
from app.bot.keyboards import main_menu_keyboard
from app.context import AppContext

router = Router(name="fallback")


@router.message(F.text.startswith("/"))
async def unknown_command(message: Message, app: AppContext) -> None:
    await message.answer(texts.unknown_command_text(), reply_markup=main_menu_keyboard())


@router.message()
async def other_messages(message: Message, app: AppContext) -> None:
    if message.text:
        await message.answer(texts.fallback_text(), reply_markup=main_menu_keyboard())
    else:
        await message.answer(texts.non_text_text(), reply_markup=main_menu_keyboard())
