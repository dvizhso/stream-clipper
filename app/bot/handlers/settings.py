"""Обработчики inline-кнопок настроек."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from app.bot.callback_data import CB_SETTINGS_CYCLE_PREFIX
from app.bot.helpers import safe_edit
from app.bot.views import get_settings_view
from app.context import AppContext
from app.services.settings_service import (
    InvalidSettingValueError,
    UnknownSettingError,
    cycle_setting as cycle_setting_value,
)
from app.utils.defaults import SETTING_SPECS

logger = logging.getLogger(__name__)

router = Router(name="settings_actions")


@router.callback_query(F.data.startswith(CB_SETTINGS_CYCLE_PREFIX))
async def cycle_setting(callback: CallbackQuery, app: AppContext) -> None:
    key = (callback.data or "")[len(CB_SETTINGS_CYCLE_PREFIX):]
    if key not in SETTING_SPECS:
        await callback.answer("Неизвестная настройка.", show_alert=True)
        return

    try:
        with app.session() as session:
            new_value = cycle_setting_value(session, key)
    except (UnknownSettingError, InvalidSettingValueError):
        logger.exception("Failed to change setting %s", key)
        await callback.answer("Не удалось сохранить настройку.", show_alert=True)
        return

    logger.info("Owner changed setting %s to %r", key, new_value)
    text, keyboard = get_settings_view(app)
    await safe_edit(callback, text, keyboard)
    await callback.answer("✅ Сохранено")
