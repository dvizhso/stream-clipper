"""Обработчики кнопок главного меню и навигационных callback-кнопок."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot.helpers import safe_edit
from app.bot.keyboards import (
    MENU_BANNERS,
    MENU_CONTROL,
    MENU_METADATA,
    MENU_NEW_CLIPS,
    MENU_PUBLICATIONS,
    MENU_SETTINGS,
    MENU_STATS,
    MENU_STREAMERS,
    back_to_settings_keyboard,
)
from app.bot.views import (
    get_banners_view,
    get_clips_view,
    get_control_view,
    get_metadata_view,
    get_publications_view,
    get_settings_view,
    get_stats_view,
    get_streamers_view,
)
from app.context import AppContext

router = Router(name="sections")


@router.message(F.text == MENU_NEW_CLIPS)
async def menu_new_clips(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_clips_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_STREAMERS)
async def menu_streamers(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_SETTINGS)
async def menu_settings(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_settings_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_BANNERS)
async def menu_banners(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_banners_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_METADATA)
async def menu_metadata(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(get_metadata_view(app))


@router.message(F.text == MENU_PUBLICATIONS)
async def menu_publications(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_publications_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_STATS)
async def menu_stats(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(get_stats_view(app))


@router.message(F.text == MENU_CONTROL)
async def menu_control(message: Message, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_control_view(app)
    await message.answer(text, reply_markup=keyboard)


# ---------------------------------------------------------------------------
# Навигационные callback-кнопки из вложенных разделов
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "nav:clips")
async def nav_clips(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_clips_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "nav:streamers")
async def nav_streamers(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_streamers_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "nav:banners")
async def nav_banners(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_banners_view(app)
    await safe_edit(callback, text, back_to_settings_keyboard(keyboard))
    await callback.answer()


@router.callback_query(F.data == "nav:pubs")
async def nav_pubs(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_publications_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "nav:settings")
async def nav_settings(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_settings_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer()


@router.callback_query(F.data == "nav:stats")
async def nav_stats(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    await safe_edit(callback, get_stats_view(app), back_to_settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "nav:control")
async def nav_control(callback: CallbackQuery, app: AppContext, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = get_control_view(app)
    await safe_edit(callback, text, back_to_settings_keyboard(keyboard))
    await callback.answer()
