"""Ответы на неизвестные команды, текст и вложения (когда бот не ждёт ввода)."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot import texts
from app.bot.keyboards import main_menu_keyboard
from app.context import AppContext

router = Router(name="fallback")


@router.message(F.text.startswith("/"))
async def unknown_command(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(texts.unknown_command_text(), reply_markup=main_menu_keyboard())


@router.message(StateFilter(None))
async def other_messages(message: Message, app: AppContext) -> None:
    if message.text:
        await message.answer(texts.fallback_text(), reply_markup=main_menu_keyboard())
    else:
        await message.answer(texts.non_text_text(), reply_markup=main_menu_keyboard())
