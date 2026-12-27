"""Обработчики кнопок главного меню."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import Message

from app.bot.keyboards import (
    MENU_BANNERS,
    MENU_CONTROL,
    MENU_METADATA,
    MENU_NEW_CLIPS,
    MENU_PUBLICATIONS,
    MENU_SETTINGS,
    MENU_STATS,
    MENU_STREAMERS,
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
async def menu_new_clips(message: Message, app: AppContext) -> None:
    await message.answer(get_clips_view(app))


@router.message(F.text == MENU_STREAMERS)
async def menu_streamers(message: Message, app: AppContext) -> None:
    await message.answer(get_streamers_view(app))


@router.message(F.text == MENU_SETTINGS)
async def menu_settings(message: Message, app: AppContext) -> None:
    text, keyboard = get_settings_view(app)
    await message.answer(text, reply_markup=keyboard)


@router.message(F.text == MENU_BANNERS)
async def menu_banners(message: Message, app: AppContext) -> None:
    await message.answer(get_banners_view(app))


@router.message(F.text == MENU_METADATA)
async def menu_metadata(message: Message, app: AppContext) -> None:
    await message.answer(get_metadata_view(app))


@router.message(F.text == MENU_PUBLICATIONS)
async def menu_publications(message: Message, app: AppContext) -> None:
    await message.answer(get_publications_view(app))


@router.message(F.text == MENU_STATS)
async def menu_stats(message: Message, app: AppContext) -> None:
    await message.answer(get_stats_view(app))


@router.message(F.text == MENU_CONTROL)
async def menu_control(message: Message, app: AppContext) -> None:
    text, keyboard = get_control_view(app)
    await message.answer(text, reply_markup=keyboard)
