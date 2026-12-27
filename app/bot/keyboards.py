"""Клавиатуры Telegram-бота."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.bot.callback_data import (
    CB_SETTINGS_CYCLE_PREFIX,
    CB_SYS_PAUSE,
    CB_SYS_REFRESH,
    CB_SYS_START,
)
from app.bot.texts import settings_button_label
from app.utils.defaults import SETTING_SPECS

# Подписи кнопок главного меню (точные тексты из технического задания)
MENU_NEW_CLIPS = "🎬 Новые нарезки"
MENU_STREAMERS = "📡 Мои стримеры"
MENU_SETTINGS = "⚙️ Настройки"
MENU_BANNERS = "🖼 Баннеры"
MENU_METADATA = "📝 Описания и хэштеги"
MENU_PUBLICATIONS = "📤 Публикации"
MENU_STATS = "📊 Статистика"
MENU_CONTROL = "⏸ Управление системой"

MENU_BUTTONS: tuple[str, ...] = (
    MENU_NEW_CLIPS,
    MENU_STREAMERS,
    MENU_SETTINGS,
    MENU_BANNERS,
    MENU_METADATA,
    MENU_PUBLICATIONS,
    MENU_STATS,
    MENU_CONTROL,
)

# Порядок кнопок настроек по строкам
_SETTINGS_ROWS: tuple[tuple[str, ...], ...] = (
    ("twitch_check_interval_minutes",),
    ("max_clips_per_day",),
    ("min_highlight_score",),
    ("max_clip_duration_seconds",),
    ("subtitle_language", "subtitle_style"),
    ("crop_template",),
    ("auto_description", "auto_hashtags"),
    ("tiktok_publishing_enabled", "instagram_publishing_enabled"),
)


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Постоянная клавиатура главного меню."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=MENU_NEW_CLIPS), KeyboardButton(text=MENU_STREAMERS)],
            [KeyboardButton(text=MENU_SETTINGS), KeyboardButton(text=MENU_BANNERS)],
            [KeyboardButton(text=MENU_METADATA), KeyboardButton(text=MENU_PUBLICATIONS)],
            [KeyboardButton(text=MENU_STATS), KeyboardButton(text=MENU_CONTROL)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел или введите команду",
    )


def control_keyboard(is_running: bool) -> InlineKeyboardMarkup:
    """Кнопки управления системой."""
    if is_running:
        toggle = InlineKeyboardButton(text="⏸ Поставить на паузу", callback_data=CB_SYS_PAUSE)
    else:
        toggle = InlineKeyboardButton(text="▶️ Запустить обработку", callback_data=CB_SYS_START)
    refresh = InlineKeyboardButton(text="🔄 Обновить", callback_data=CB_SYS_REFRESH)
    return InlineKeyboardMarkup(inline_keyboard=[[toggle], [refresh]])


def settings_keyboard(values: Mapping[str, Any]) -> InlineKeyboardMarkup:
    """Кнопки изменения настроек: каждое нажатие переключает значение."""
    rows: list[list[InlineKeyboardButton]] = []
    for row_keys in _SETTINGS_ROWS:
        row: list[InlineKeyboardButton] = []
        for key in row_keys:
            # Настройка может отсутствовать в values только при ошибке программиста
            value = values.get(key, SETTING_SPECS[key].default)
            row.append(
                InlineKeyboardButton(
                    text=settings_button_label(key, value),
                    callback_data=f"{CB_SETTINGS_CYCLE_PREFIX}{key}",
                )
            )
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)
