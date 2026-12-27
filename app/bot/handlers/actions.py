"""Обработчики inline-кнопок управления системой."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.callback_data import CB_SYS_PAUSE, CB_SYS_REFRESH, CB_SYS_START
from app.bot.helpers import safe_edit
from app.bot.views import get_control_view
from app.context import AppContext
from app.services.system_service import set_running

logger = logging.getLogger(__name__)

router = Router(name="system_actions")


@router.callback_query(F.data == CB_SYS_PAUSE)
async def pause_system(callback: CallbackQuery, app: AppContext) -> None:
    with app.session() as session:
        set_running(session, False)
    logger.info("Owner paused the system via inline button")
    text, keyboard = get_control_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("⏸ Система поставлена на паузу")


@router.callback_query(F.data == CB_SYS_START)
async def resume_system(callback: CallbackQuery, app: AppContext) -> None:
    with app.session() as session:
        set_running(session, True)
    logger.info("Owner resumed the system via inline button")
    text, keyboard = get_control_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("▶️ Обработка запущена")


@router.callback_query(F.data == CB_SYS_REFRESH)
async def refresh_control(callback: CallbackQuery, app: AppContext) -> None:
    text, keyboard = get_control_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("🔄 Статус обновлён")
