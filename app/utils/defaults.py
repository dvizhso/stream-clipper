"""Значения по умолчанию для настроек автоматизации.

Настройки хранятся в таблице settings (ключ → JSON-значение).
Список ниже — единственный источник допустимых ключей и вариантов значений.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Этапы и лимиты, используемые в нескольких модулях
DEFAULT_TWITCH_CHECK_INTERVAL_MINUTES = 15
DEFAULT_MAX_CLIPS_PER_DAY = 10
DEFAULT_MIN_HIGHLIGHT_SCORE = 60
DEFAULT_MAX_CLIP_DURATION_SECONDS = 60
DEFAULT_SUBTITLE_LANGUAGE = "auto"
DEFAULT_SUBTITLE_STYLE = "classic_white"
DEFAULT_CROP_TEMPLATE = "auto_face"

# Допустимые длительности роликов (секунды)
CLIP_DURATION_OPTIONS: tuple[int, ...] = (15, 30, 45, 60, 90)

# Категории интересных моментов (этап 3)
HIGHLIGHT_CATEGORIES: tuple[str, ...] = (
    "funny",
    "unexpected",
    "emotional",
    "gameplay",
    "argument",
    "victory",
    "defeat",
    "statement",
    "answer",
    "reaction",
    "chat",
    "other",
)


@dataclass(frozen=True)
class SettingSpec:
    """Описание одной настройки: ключ, значение по умолчанию и допустимые варианты."""

    key: str
    default: Any
    options: tuple[Any, ...] = ()
    is_toggle: bool = False

    @property
    def kind(self) -> str:
        if self.is_toggle:
            return "toggle"
        return "choice"


SETTING_SPECS: dict[str, SettingSpec] = {
    "twitch_check_interval_minutes": SettingSpec(
        key="twitch_check_interval_minutes",
        default=DEFAULT_TWITCH_CHECK_INTERVAL_MINUTES,
        options=(5, 10, 15, 30, 60),
    ),
    "max_clips_per_day": SettingSpec(
        key="max_clips_per_day",
        default=DEFAULT_MAX_CLIPS_PER_DAY,
        options=(3, 5, 10, 20, 50),
    ),
    "min_highlight_score": SettingSpec(
        key="min_highlight_score",
        default=DEFAULT_MIN_HIGHLIGHT_SCORE,
        options=(40, 50, 60, 70, 80),
    ),
    "max_clip_duration_seconds": SettingSpec(
        key="max_clip_duration_seconds",
        default=DEFAULT_MAX_CLIP_DURATION_SECONDS,
        options=CLIP_DURATION_OPTIONS,
    ),
    "subtitle_language": SettingSpec(
        key="subtitle_language",
        default=DEFAULT_SUBTITLE_LANGUAGE,
        options=("auto", "en", "de"),
    ),
    "subtitle_style": SettingSpec(
        key="subtitle_style",
        default=DEFAULT_SUBTITLE_STYLE,
        options=("classic_white", "outlined", "keywords", "dynamic"),
    ),
    "crop_template": SettingSpec(
        key="crop_template",
        default=DEFAULT_CROP_TEMPLATE,
        options=("auto_face", "facecam_top", "facecam_overlay", "blurred_background"),
    ),
    "auto_description": SettingSpec(
        key="auto_description",
        default=True,
        is_toggle=True,
    ),
    "auto_hashtags": SettingSpec(
        key="auto_hashtags",
        default=True,
        is_toggle=True,
    ),
    "tiktok_publishing_enabled": SettingSpec(
        key="tiktok_publishing_enabled",
        default=False,
        is_toggle=True,
    ),
    "instagram_publishing_enabled": SettingSpec(
        key="instagram_publishing_enabled",
        default=False,
        is_toggle=True,
    ),
    "youtube_publishing_enabled": SettingSpec(
        key="youtube_publishing_enabled",
        default=False,
        is_toggle=True,
    ),
}

# Порядок отображения настроек в интерфейсе
SETTINGS_DISPLAY_ORDER: tuple[str, ...] = tuple(SETTING_SPECS.keys())
