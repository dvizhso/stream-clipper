"""Клавиатуры Telegram-бота."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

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
from app.bot.texts import (
    BANNER_PLACEMENT_LABELS,
    CROP_TEMPLATE_SHORT,
    PLATFORM_LABELS,
    SUBTITLE_STYLE_SHORT,
    settings_button_label,
)
from app.services.banner_service import BANNER_PLACEMENT_NAMES
from app.utils.defaults import SETTING_SPECS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.services.clip_service import ClipDetail
    from app.services.content_service import BannerView, SocialAccountView, StreamerView
    from app.services.publication_service import ApprovedClipPublicationView

PLATFORM_ORDER: tuple[str, ...] = ("tiktok", "instagram", "youtube")

# Подписи кнопок главного меню
MENU_NEW_CLIPS = "🎬 Новые нарезки"
MENU_STREAMERS = "📡 Мои стримеры"
MENU_SETTINGS = "⚙️ Настройки"
MENU_PUBLICATIONS = "📤 Публикации"
# Вторичные разделы: остаются доступны из «⚙️ Настройки» и по командам
MENU_BANNERS = "🖼 Баннеры"
MENU_METADATA = "📝 Описания и хэштеги"
MENU_STATS = "📊 Статистика"
MENU_CONTROL = "⏸ Управление системой"

# В главном меню — только самое важное
MENU_BUTTONS: tuple[str, ...] = (
    MENU_NEW_CLIPS,
    MENU_STREAMERS,
    MENU_PUBLICATIONS,
    MENU_SETTINGS,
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
    ("youtube_publishing_enabled",),
)


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Постоянная клавиатура главного меню: только основные разделы."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=MENU_NEW_CLIPS), KeyboardButton(text=MENU_STREAMERS)],
            [KeyboardButton(text=MENU_PUBLICATIONS), KeyboardButton(text=MENU_SETTINGS)],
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
    # Вторичные разделы, убранные из главного меню, доступны отсюда
    rows.append(
        [
            InlineKeyboardButton(text="🖼 Баннеры", callback_data="nav:banners"),
            InlineKeyboardButton(text="📊 Статистика", callback_data="nav:stats"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="⏸ Управление системой", callback_data="nav:control"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_to_settings_keyboard(base: InlineKeyboardMarkup | None = None) -> InlineKeyboardMarkup:
    """Добавляет к клавиатуре вторичного раздела кнопку возврата в настройки."""
    rows = list(base.inline_keyboard) if base is not None else []
    rows.append([InlineKeyboardButton(text="⚙️ Назад в настройки", callback_data="nav:settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------------------------------------------------------------------
# Вспомогательные конструкторы строк
# ---------------------------------------------------------------------------


def _data_button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def _url_button(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=url)


def _back_button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def _permission_short(streamer: "StreamerView") -> str:
    if streamer.permission_status == "verified":
        return "права подтверждены"
    if streamer.permission_status == "rejected":
        return "права не подтверждены"
    if streamer.permission_status == "pending":
        return "права на проверке"
    return "права не проверены"


# ---------------------------------------------------------------------------
# Стримеры
# ---------------------------------------------------------------------------


def streamers_keyboard(streamers: list["StreamerView"], twitch_configured: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for streamer in streamers:
        icon = "📡" if streamer.tracking_enabled else "⏸"
        rows.append(
            [
                _data_button(
                    f"{icon} {streamer.username} · {_permission_short(streamer)}",
                    f"str:open:{streamer.id}",
                )
            ]
        )
    rows.append([_data_button("➕ Добавить стримера", "str:add")])
    poll_label = "🔄 Проверить Twitch" if twitch_configured else "🔄 Проверить Twitch (не настроен)"
    rows.append([_data_button(poll_label, "str:poll")])
    rows.append([_data_button("🔄 Обновить список", "str:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def streamer_card_keyboard(streamer: "StreamerView") -> InlineKeyboardMarkup:
    sid = streamer.id
    rows: list[list[InlineKeyboardButton]] = [
        [
            _data_button("✏️ Источник права", f"str:source:{sid}"),
            _data_button("📝 Заметки", f"str:notes:{sid}"),
        ],
        [
            _data_button(
                f"🎬 Монтаж: {'✅ да' if streamer.editing_allowed else '❌ нет'}",
                f"str:togedit:{sid}",
            ),
            _data_button(
                f"📢 Распространение: {'✅ да' if streamer.redistribution_allowed else '❌ нет'}",
                f"str:togred:{sid}",
            ),
        ],
        [
            _data_button("✅ Подтвердить права", f"str:verify:{sid}"),
            _data_button("🚫 Отклонить права", f"str:rejectperm:{sid}"),
        ],
        [_data_button("📤 Загрузить видео", f"upl:start:{sid}")],
        [
            _data_button(
                "⏸ Пауза отслеживания" if streamer.tracking_enabled else "▶️ Возобновить отслеживание",
                f"str:track:{sid}",
            )
        ],
        [_data_button("🗑 Удалить стримера", f"str:del:{sid}")],
        [_back_button("⬅️ К списку стримеров", "str:list")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def streamer_delete_confirm_keyboard(streamer_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _data_button("🗑 Да, удалить", f"str:delconfirm:{streamer_id}"),
                _back_button("Отмена", f"str:open:{streamer_id}"),
            ]
        ]
    )


def cancel_keyboard(callback_data: str, label: str = "✖️ Отмена") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_data_button(label, callback_data)]])


def upload_prompt_keyboard(streamer_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _back_button("✖️ Отмена", "upl:cancel"),
                _back_button("⬅️ К стримеру", f"str:open:{streamer_id}"),
            ]
        ]
    )


# ---------------------------------------------------------------------------
# Баннеры
# ---------------------------------------------------------------------------


def banners_keyboard(banners: list["BannerView"]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for banner in banners:
        flags = "вкл" if banner.enabled else "выкл"
        if banner.default_enabled:
            flags += ", по умолчанию"
        rows.append(
            [
                _data_button(
                    f"🖼 {banner.name} · {banner.type.upper()} · {flags}",
                    f"ban:open:{banner.id}",
                )
            ]
        )
    rows.append([_data_button("➕ Добавить баннер", "ban:add")])
    rows.append([_data_button("🔄 Обновить список", "ban:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def banner_card_keyboard(banner: "BannerView") -> InlineKeyboardMarkup:
    bid = banner.id
    placement = BANNER_PLACEMENT_LABELS.get(banner.placement, banner.placement)
    rows: list[list[InlineKeyboardButton]] = [
        [
            _data_button(
                "⭐ Убрать из баннеров по умолчанию"
                if banner.default_enabled
                else "⭐ Сделать баннером по умолчанию",
                f"ban:default:{bid}",
            )
        ],
        [
            _data_button(
                "⏸ Отключить баннер" if banner.enabled else "▶️ Включить баннер",
                f"ban:toggle:{bid}",
            )
        ],
        [_data_button(f"📍 Размещение: {placement}", f"ban:place:{bid}")],
        [_data_button("🗑 Удалить баннер", f"ban:delete:{bid}")],
        [_back_button("⬅️ К списку баннеров", "ban:list")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def banner_delete_confirm_keyboard(banner_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _data_button("🗑 Да, удалить", f"ban:delconfirm:{banner_id}"),
                _back_button("Отмена", f"ban:open:{banner_id}"),
            ]
        ]
    )


# ---------------------------------------------------------------------------
# Нарезки
# ---------------------------------------------------------------------------


def clips_list_keyboard(
    pending: list[Any], failed: list[Any]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [_data_button("🎬 Новое видео", "clip:new")],
    ]
    for clip in pending:
        rows.append(
            [
                _data_button(
                    f"🎬 #{clip.id} · {clip.streamer_name} · {clip.score}/100",
                    f"clip:open:{clip.id}",
                )
            ]
        )
    for clip in failed:
        rows.append(
            [
                _data_button(
                    f"⚠️ #{clip.id} · {clip.streamer_name} · ошибка сборки",
                    f"clip:open:{clip.id}",
                )
            ]
        )
    rows.append([_data_button("🔄 Обновить список", "nav:clips")])
    if not pending and not failed:
        rows.append([_data_button("📡 Мои стримеры", "nav:streamers")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _clip_edit_rows(detail: "ClipDetail") -> list[list[InlineKeyboardButton]]:
    cid = detail.id
    crop = CROP_TEMPLATE_SHORT.get(detail.crop_template, detail.crop_template)
    style = SUBTITLE_STYLE_SHORT.get(detail.subtitle_style, detail.subtitle_style)
    banner_label = detail.banner_name or "без баннера"
    if len(banner_label) > 18:
        banner_label = banner_label[:17] + "…"
    subs = "вкл" if detail.subtitles_enabled else "выкл"
    return [
        [
            _data_button("⬅️ Начало −2с", f"clip:trim:{cid}:start:-2"),
            _data_button("Начало +2с ➡️", f"clip:trim:{cid}:start:2"),
        ],
        [
            _data_button("⬅️ Конец −2с", f"clip:trim:{cid}:end:-2"),
            _data_button("Конец +2с ➡️", f"clip:trim:{cid}:end:2"),
        ],
        [
            _data_button(f"📐 Кадрирование: {crop}", f"clip:crop:{cid}"),
            _data_button(f"💬 Субтитры: {subs}", f"clip:subs:{cid}"),
        ],
        [
            _data_button(f"🎨 Стиль: {style}", f"clip:style:{cid}"),
            _data_button(f"🖼 Баннер: {banner_label}", f"clip:banner:{cid}"),
        ],
        [_data_button("📝 Описание и хэштеги", f"clip:meta:{cid}")],
    ]


def clip_card_keyboard(detail: "ClipDetail") -> InlineKeyboardMarkup:
    cid = detail.id
    rows: list[list[InlineKeyboardButton]] = []
    status = detail.status
    if status in ("ready_for_review", "awaiting_approval"):
        rows.append(
            [
                _data_button("✅ Одобрить", f"clip:approve:{cid}"),
                _data_button("❌ Отклонить", f"clip:reject:{cid}"),
            ]
        )
        rows.extend(_clip_edit_rows(detail))
        rows.append([_data_button("🔄 Обновить карточку", f"clip:refresh:{cid}")])
        rows.append([_back_button("⬅️ К нарезкам", "nav:clips")])
    elif status == "pending_render":
        rows.extend(_clip_edit_rows(detail))
        rows.append(
            [
                _data_button("🔄 Обновить карточку", f"clip:refresh:{cid}"),
                _back_button("⬅️ К нарезкам", "nav:clips"),
            ]
        )
    elif status == "rendering":
        rows.append(
            [
                _data_button("🔄 Обновить карточку", f"clip:refresh:{cid}"),
                _back_button("⬅️ К нарезкам", "nav:clips"),
            ]
        )
    elif status == "failed":
        rows.append([_data_button("🔁 Повторить сборку", f"clip:retry:{cid}")])
        rows.append([_back_button("⬅️ К нарезкам", "nav:clips")])
    elif status == "approved":
        rows.append([_data_button("📤 Опубликовать", f"pub:clip:{cid}")])
        rows.append([_data_button("💾 Сохранить без публикации", f"clip:save:{cid}")])
        rows.append([_data_button("📝 Описание и хэштеги", f"clip:meta:{cid}")])
        rows.append([_data_button("🔄 Обновить карточку", f"clip:refresh:{cid}")])
    elif status in ("saved_without_publishing", "published", "publishing_failed"):
        rows.append([_data_button("📤 Публикации этой нарезки", f"pub:clip:{cid}")])
        rows.append([_data_button("📝 Описание и хэштеги", f"clip:meta:{cid}")])
        rows.append([_data_button("🔄 Обновить карточку", f"clip:refresh:{cid}")])
    elif status in ("ready_to_publish", "publishing"):
        rows.append([_data_button("📤 Публикации этой нарезки", f"pub:clip:{cid}")])
        rows.append([_data_button("🔄 Обновить карточку", f"clip:refresh:{cid}")])
    else:  # rejected и прочие
        rows.append(
            [
                _data_button("🔄 Обновить карточку", f"clip:refresh:{cid}"),
                _back_button("⬅️ К нарезкам", "nav:clips"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def clip_reject_confirm_keyboard(clip_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _data_button("❌ Да, отклонить", f"clip:rejectconfirm:{clip_id}"),
                _back_button("Отмена", f"clip:refresh:{clip_id}"),
            ]
        ]
    )


def clip_metadata_keyboard(detail: "ClipDetail") -> InlineKeyboardMarkup:
    cid = detail.id
    rows: list[list[InlineKeyboardButton]] = [
        [_data_button("🔄 Другой вариант описания", f"clip:metacycle:{cid}")],
        [
            _data_button("✏️ Изменить описание", f"clip:metadesc:{cid}"),
            _data_button("#️⃣ Изменить хэштеги", f"clip:metatags:{cid}"),
        ],
        [_data_button("♻️ Перегенерировать автоматически", f"clip:metagen:{cid}")],
        [_back_button("⬅️ К нарезке", f"clip:card:{cid}")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def clip_banner_select_keyboard(
    detail: "ClipDetail", banners: list["BannerView"]
) -> InlineKeyboardMarkup:
    cid = detail.id
    rows: list[list[InlineKeyboardButton]] = []
    for banner in banners:
        if not banner.enabled:
            continue
        placement = BANNER_PLACEMENT_LABELS.get(banner.placement, banner.placement)
        rows.append(
            [
                _data_button(
                    f"🖼 {banner.name} ({banner.type.upper()}, {placement})",
                    f"clip:bannerset:{cid}:{banner.id}",
                )
            ]
        )
    if detail.banner_id is not None:
        current = BANNER_PLACEMENT_NAMES.get(detail.banner_placement, detail.banner_placement)
        rows.append([_data_button(f"📍 Размещение: {current}", f"clip:bannerplace:{cid}")])
        rows.append([_data_button("🚫 Убрать баннер с нарезки", f"clip:banneroff:{cid}")])
    rows.append([_back_button("⬅️ К нарезке", f"clip:card:{cid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------------------------------------------------------------------
# Публикации
# ---------------------------------------------------------------------------


def _short_name(name: str, limit: int = 24) -> str:
    return name if len(name) <= limit else name[: limit - 1] + "…"


def publications_keyboard(
    accounts: Mapping[str, "Sequence[SocialAccountView]"],
    clips: list["ApprovedClipPublicationView"],
    configured: Mapping[str, bool],
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for platform in PLATFORM_ORDER:
        label = PLATFORM_LABELS[platform]
        visible = [
            account
            for account in (accounts.get(platform) or [])
            if account.connection_status != "disconnected"
        ]
        for account in visible:
            name = _short_name(account.account_name or label)
            if len(visible) > 1 and account.connection_status == "connected":
                if account.is_active:
                    rows.append([_data_button(f"⭐ Активный аккаунт: {name} ({label})", f"pub:active:{platform}:{account.id}")])
                else:
                    rows.append(
                        [
                            _data_button(
                                f"🔄 Сделать активным: {name} ({label})",
                                f"pub:active:{platform}:{account.id}",
                            )
                        ]
                    )
            if len(visible) == 1:
                disconnect_cb = f"pub:disconnect:{platform}"
                disconnect_label = f"🔌 Отключить {label}"
            else:
                disconnect_cb = f"pub:disconnect:{platform}:{account.id}"
                disconnect_label = f"🔌 Отключить: {name} ({label})"
            if account.connection_status == "expired":
                disconnect_label = "⚠️ " + disconnect_label
            rows.append([_data_button(disconnect_label, disconnect_cb)])
        has_any = bool(visible)
        icon = "➕" if has_any else ("🔗" if configured.get(platform) else "⚙️")
        verb = "Добавить аккаунт" if has_any else "Подключить"
        rows.append([_data_button(f"{icon} {verb} {label}", f"pub:connect:{platform}")])
    for clip in clips:
        rows.append(
            [
                _data_button(
                    f"📤 #{clip.clip_id} · {clip.streamer_name} · {clip.score}/100",
                    f"pub:clip:{clip.clip_id}",
                )
            ]
        )
    rows.append([_data_button("🔄 Обновить", "pub:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def publication_clip_keyboard(view: "ApprovedClipPublicationView") -> InlineKeyboardMarkup:
    cid = view.clip_id
    rows: list[list[InlineKeyboardButton]] = []
    for platform in PLATFORM_ORDER:
        if not view.enabled_for(platform):
            continue
        label = PLATFORM_LABELS[platform]
        options = view.accounts_for(platform)
        connected = [item for item in options if item.connection_status == "connected"]
        if not connected:
            continue
        if len(connected) == 1:
            option = connected[0]
            status = option.publication_status
            if status in ("published", "pending", "publishing"):
                continue
            text = (
                f"🔁 Повторить публикацию в {label}"
                if status == "failed"
                else f"📤 Опубликовать в {label}"
            )
            rows.append([_data_button(text, f"pub:pick:{cid}:{platform}")])
            continue
        for option in connected:
            status = option.publication_status
            if status in ("published", "pending", "publishing"):
                continue
            name = _short_name(option.account_name)
            if status == "failed":
                text = f"🔁 {label}: повторить — {name}"
            else:
                text = f"📤 {label}: {name}"
            rows.append(
                [_data_button(text, f"pub:pick:{cid}:{platform}:{option.account_id}")]
            )
    rows.append([_back_button("⬅️ К публикациям", "pub:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def publication_confirm_keyboard(
    clip_id: int, platform: str, account_id: int | None = None
) -> InlineKeyboardMarkup:
    confirm_cb = f"pub:confirm:{clip_id}:{platform}"
    if account_id is not None:
        confirm_cb += f":{account_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_data_button("✅ Подтвердить публикацию", confirm_cb)],
            [_back_button("⬅️ Назад", f"pub:clip:{clip_id}")],
        ]
    )


def oauth_connect_keyboard(platform: str, url: str) -> InlineKeyboardMarkup:
    label = PLATFORM_LABELS.get(platform, platform)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_url_button(f"🌐 Открыть страницу авторизации {label}", url)],
            [_back_button("⬅️ К публикациям", "pub:list")],
        ]
    )


def disconnect_confirm_keyboard(
    platform: str, account_id: int | None = None, account_name: str | None = None
) -> InlineKeyboardMarkup:
    label = PLATFORM_LABELS.get(platform, platform)
    button_label = f"🔌 Да, отключить {label}"
    if account_name:
        button_label = f"🔌 Да, отключить: {_short_name(account_name)}"
    callback = f"pub:disconnectdo:{platform}"
    if account_id is not None:
        callback += f":{account_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _data_button(button_label, callback),
                _back_button("Отмена", "pub:list"),
            ]
        ]
    )
