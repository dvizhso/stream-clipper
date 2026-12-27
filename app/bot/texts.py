"""Тексты интерфейса Telegram-бота.

Весь пользовательский интерфейс — на русском языке. Технические значения
(статусы в БД, ключи настроек) переводятся здесь в понятные русские подписи.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from typing import Any, Mapping

from app.services.content_service import (
    BannerView,
    MetadataView,
    PendingClipView,
    PublicationView,
    SocialAccountView,
    StreamerView,
)
from app.services.stats_service import StatsSummary

ACCESS_DENIED_MESSAGE = "⛔ Доступ запрещён. Этот бот доступен только владельцу."
ACCESS_DENIED_CALLBACK = "⛔ Доступ запрещён."

STREAM_STATUS_LABELS: dict[str, str] = {
    "discovered": "обнаружен",
    "analyzing": "анализируется",
    "processing": "обрабатывается",
    "ready_for_review": "готов к проверке",
    "awaiting_approval": "ждёт одобрения",
    "approved": "одобрен",
    "rejected": "отклонён",
    "ready_to_publish": "готов к публикации",
    "publishing": "публикуется",
    "published": "опубликован",
    "publishing_failed": "ошибка публикации",
    "saved_without_publishing": "сохранён без публикации",
    "failed": "ошибка обработки",
}

PERMISSION_STATUS_LABELS: dict[str, str] = {
    "unknown": "не проверено",
    "pending": "на проверке",
    "verified": "подтверждено",
    "rejected": "не подтверждено",
}

PLATFORM_LABELS: dict[str, str] = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
}

PUBLICATION_STATUS_LABELS: dict[str, str] = {
    "pending": "ожидает",
    "publishing": "публикуется",
    "published": "опубликовано",
    "failed": "ошибка",
}

ACCOUNT_STATUS_LABELS: dict[str, str] = {
    "disconnected": "не подключён",
    "connected": "подключён",
    "expired": "токен истёк",
    "error": "ошибка подключения",
}

CATEGORY_LABELS: dict[str, str] = {
    "funny": "смешной момент",
    "unexpected": "неожиданный момент",
    "emotional": "эмоциональная реакция",
    "gameplay": "интересный геймплей",
    "argument": "спор",
    "victory": "победа",
    "defeat": "поражение",
    "statement": "интересное высказывание",
    "answer": "неожиданный ответ",
    "reaction": "яркая реакция",
    "chat": "реакция на чат",
    "other": "другое",
}

SUBTITLE_LANGUAGE_NAMES: dict[str, str] = {
    "auto": "авто (язык оригинала)",
    "en": "English",
    "de": "Deutsch",
}

SUBTITLE_LANGUAGE_SHORT: dict[str, str] = {
    "auto": "авто",
    "en": "English",
    "de": "Deutsch",
}

SUBTITLE_STYLE_NAMES: dict[str, str] = {
    "classic_white": "классический белый",
    "outlined": "белый с чёрной обводкой",
    "keywords": "с подсветкой ключевых слов",
    "dynamic": "динамичный (по словам)",
}

SUBTITLE_STYLE_SHORT: dict[str, str] = {
    "classic_white": "белый",
    "outlined": "с обводкой",
    "keywords": "ключевые слова",
    "dynamic": "динамичный",
}

CROP_TEMPLATE_NAMES: dict[str, str] = {
    "auto_face": "авто по лицу",
    "facecam_top": "лицо сверху, геймплей снизу",
    "facecam_overlay": "геймплей на весь экран + окно лица",
    "blurred_background": "по центру с размытым фоном",
}

CROP_TEMPLATE_SHORT: dict[str, str] = {
    "auto_face": "авто",
    "facecam_top": "лицо сверху",
    "facecam_overlay": "окно с лицом",
    "blurred_background": "размытый фон",
}


# ---------------------------------------------------------------------------
# Вспомогательные функции форматирования
# ---------------------------------------------------------------------------


def format_dt(value: datetime | None) -> str:
    """Дата и время в UTC в понятном виде."""
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def format_duration(seconds: float | None) -> str:
    """Длительность в секундах → «34 сек», «2 мин 13 сек», «1 ч 5 мин»."""
    if seconds is None:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"{total} сек"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} мин {sec} сек" if sec else f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин"


def _on_off(value: Any) -> str:
    return "вкл" if bool(value) else "выкл"


def _shorten(text: str, limit: int = 80) -> str:
    cleaned = " ".join(str(text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _hashtags_line(tags: tuple[str, ...] | list[str]) -> str:
    parts = []
    for tag in tags:
        tag = str(tag).strip()
        if not tag:
            continue
        parts.append(tag if tag.startswith("#") else "#" + tag)
    return " ".join(parts)


def _state_phrase(is_running: bool) -> str:
    return "▶️ работает" if is_running else "⏸ на паузе"


# ---------------------------------------------------------------------------
# Главное меню, помощь, доступ
# ---------------------------------------------------------------------------


def welcome_text(is_running: bool = True) -> str:
    return (
        "👋 <b>Добро пожаловать в панель управления Stream Clipper!</b>\n\n"
        "Здесь вы управляете стримерами, нарезками, баннерами и публикациями — "
        "без терминала и правки кода.\n\n"
        f"Состояние системы: {_state_phrase(is_running)}\n"
        "Выберите раздел в меню ниже или введите команду. /help — справка."
    )


def help_text() -> str:
    return (
        "ℹ️ <b>Помощь</b>\n\n"
        "<b>Команды</b>\n"
        "/start — открыть главное меню и запустить систему\n"
        "/stop — остановить обработку новых задач\n"
        "/status — показать состояние системы\n"
        "/settings — открыть настройки\n"
        "/help — эта справка\n\n"
        "<b>Разделы меню</b>\n"
        "• 🎬 Новые нарезки — ролики, которые ждут проверки\n"
        "• 📡 Мои стримеры — каналы на отслеживании\n"
        "• ⚙️ Настройки — интервал проверки, лимиты, субтитры и оформление\n"
        "• 🖼 Баннеры — библиотека баннеров\n"
        "• 📝 Описания и хэштеги — тексты для роликов\n"
        "• 📤 Публикации — подключённые аккаунты и результаты публикаций\n"
        "• 📊 Статистика — реальные показатели работы\n"
        "• ⏸ Управление системой — пауза и возобновление\n\n"
        "Сейчас работает этап 1: бот, меню, доступ владельца, база данных и "
        "управление системой. Остальные возможности подключаются по этапам — "
        "следите за подсказками в разделах."
    )


def stop_text() -> str:
    return (
        "⏸ <b>Система остановлена</b>\n\n"
        "Новые задачи в обработку не берутся. Уже начатые задачи завершатся, "
        "а все данные сохранятся.\n"
        "Чтобы возобновить работу, отправьте /start."
    )


def unknown_command_text() -> str:
    return (
        "Команда пока недоступна. Доступные команды: "
        "/start, /stop, /status, /settings, /help."
    )


def fallback_text() -> str:
    return "Не совсем понял сообщение. Воспользуйтесь кнопками меню или командой /help."


def non_text_text() -> str:
    return (
        "📎 Приём файлов пока не настроен. Загрузка баннеров (GIF, картинки, "
        "короткие видео) через Telegram появится на этапе 4.\n"
        "А пока пользуйтесь кнопками меню и командами — /help."
    )


def access_denied_text() -> str:
    return ACCESS_DENIED_MESSAGE


# ---------------------------------------------------------------------------
# Статус, статистика, управление системой
# ---------------------------------------------------------------------------


def status_text(
    is_running: bool,
    stats: StatsSummary,
    updated_at: datetime | None,
    paused_at: datetime | None = None,
) -> str:
    state_line = _state_phrase(is_running)
    if not is_running and paused_at is not None:
        state_line += f" (с {format_dt(paused_at)})"

    return (
        "📊 <b>Статус системы</b>\n\n"
        f"Состояние: {state_line}\n"
        f"Стримеров на отслеживании: {stats.streamers_total}\n"
        f"Проверено стримов: {stats.streams_total}\n"
        f"Найдено моментов: {stats.moments_total}\n"
        f"Нарезок создано: {stats.clips_total}\n"
        f"Ждут проверки: {stats.clips_pending_review}\n"
        f"Успешных публикаций: {stats.publications_published}\n\n"
        f"Последнее изменение состояния: {format_dt(updated_at)}"
    )


def stats_text(stats: StatsSummary) -> str:
    return (
        "📊 <b>Статистика</b>\n\n"
        f"📡 Стримеров: {stats.streamers_total}\n"
        f"📺 Проверено стримов: {stats.streams_total}\n"
        f"🔎 Найдено моментов: {stats.moments_total}\n"
        f"🎬 Обработано видео: {stats.clips_processed}\n"
        f"✅ Одобрено: {stats.clips_approved}\n"
        f"❌ Отклонено: {stats.clips_rejected}\n"
        f"📤 Успешных публикаций: {stats.publications_published}\n"
        f"⚠️ Ошибок публикации: {stats.publications_failed}\n"
        f"⏱ Среднее время обработки: {format_duration(stats.avg_processing_seconds)}\n\n"
        "<i>Все показатели рассчитаны по данным приложения. Просмотры и лайки "
        "появятся после подключения официальных API платформ.</i>"
    )


def control_text(is_running: bool, paused_at: datetime | None = None) -> str:
    if is_running:
        return (
            "⏸ <b>Управление системой</b>\n\n"
            f"Текущее состояние: {_state_phrase(True)}\n\n"
            "Здесь можно поставить обработку на паузу или возобновить её. "
            "Пауза останавливает только новые задачи: уже созданные нарезки "
            "и данные сохраняются."
        )
    return (
        "⏸ <b>Управление системой</b>\n\n"
        f"Текущее состояние: {_state_phrase(False)}\n"
        f"Пауза установлена: {format_dt(paused_at)}\n\n"
        "Новые задачи не берутся в обработку. Нажмите «▶️ Запустить обработку» "
        "или отправьте /start, чтобы возобновить работу."
    )


# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------


def settings_text(values: Mapping[str, Any], default_banner_name: str | None) -> str:
    banner = escape(default_banner_name) if default_banner_name else "не выбран"
    return (
        "⚙️ <b>Настройки</b>\n\n"
        f"⏱ Проверка Twitch: каждые {values['twitch_check_interval_minutes']} мин\n"
        f"🎬 Максимум нарезок в день: {values['max_clips_per_day']}\n"
        f"🎯 Минимальная оценка: {values['min_highlight_score']} из 100\n"
        f"✂️ Максимальная длительность: {values['max_clip_duration_seconds']} сек\n"
        f"🌍 Язык субтитров: {SUBTITLE_LANGUAGE_NAMES.get(values['subtitle_language'], values['subtitle_language'])}\n"
        f"💬 Стиль субтитров: {SUBTITLE_STYLE_NAMES.get(values['subtitle_style'], values['subtitle_style'])}\n"
        f"📐 Шаблон кадрирования: {CROP_TEMPLATE_NAMES.get(values['crop_template'], values['crop_template'])}\n"
        f"🖼 Баннер по умолчанию: {banner}\n"
        f"📝 Автоматические описания: {_on_off(values['auto_description'])}\n"
        f"#️⃣ Автоматические хэштеги: {_on_off(values['auto_hashtags'])}\n"
        f"📤 Публикация в TikTok: {_on_off(values['tiktok_publishing_enabled'])}\n"
        f"📤 Публикация в Instagram: {_on_off(values['instagram_publishing_enabled'])}\n\n"
        "<i>Нажмите на кнопку ниже, чтобы изменить значение. Публикация станет "
        "доступна после подключения аккаунтов (этап 6).</i>"
    )


def settings_button_label(key: str, value: Any) -> str:
    """Короткая подпись кнопки настройки."""
    if key == "twitch_check_interval_minutes":
        return f"⏱ Интервал: {value} мин"
    if key == "max_clips_per_day":
        return f"🎬 Лимит: {value} в день"
    if key == "min_highlight_score":
        return f"🎯 Оценка: {value}"
    if key == "max_clip_duration_seconds":
        return f"✂️ Длительность: {value} сек"
    if key == "subtitle_language":
        return f"🌍 Субтитры: {SUBTITLE_LANGUAGE_SHORT.get(value, value)}"
    if key == "subtitle_style":
        return f"💬 Стиль: {SUBTITLE_STYLE_SHORT.get(value, value)}"
    if key == "crop_template":
        return f"📐 Кадрирование: {CROP_TEMPLATE_SHORT.get(value, value)}"
    if key == "auto_description":
        return f"📝 Автоописания: {_on_off(value)}"
    if key == "auto_hashtags":
        return f"#️⃣ Автохэштеги: {_on_off(value)}"
    if key == "tiktok_publishing_enabled":
        return f"📤 TikTok: {_on_off(value)}"
    if key == "instagram_publishing_enabled":
        return f"📤 Instagram: {_on_off(value)}"
    return f"{key}: {value}"


# ---------------------------------------------------------------------------
# Разделы меню
# ---------------------------------------------------------------------------


def clips_text(clips: list[PendingClipView], total_pending: int) -> str:
    if not clips:
        return (
            "🎬 <b>Новые нарезки</b>\n\n"
            "Пока новых нарезок нет. Когда система смонтирует ролик, он появится "
            "здесь и придёт вам на проверку."
        )

    lines = ["🎬 <b>Новые нарезки</b>", ""]
    for index, clip in enumerate(clips, start=1):
        category = CATEGORY_LABELS.get(clip.category or "", clip.category or "")
        parts = [
            f"Нарезка #{clip.id}",
            escape(clip.streamer_name),
            f"{clip.score}/100",
        ]
        if category:
            parts.append(escape(category))
        if clip.duration:
            parts.append(format_duration(clip.duration))
        parts.append(STREAM_STATUS_LABELS.get(clip.status, clip.status))
        lines.append(f"{index}. " + " · ".join(parts))
    lines.append("")
    lines.append(f"Всего ждут проверки: {total_pending}")
    lines.append(
        "<i>Карточки с кнопками одобрения и редактирования появятся на этапе 5.</i>"
    )
    return "\n".join(lines)


def streamers_text(streamers: list[StreamerView]) -> str:
    if not streamers:
        return (
            "📡 <b>Мои стримеры</b>\n\n"
            "Пока ни один стример не добавлен.\n\n"
            "Добавление каналов Twitch и проверка прав на использование контента "
            "появятся на этапе 2."
        )

    lines = ["📡 <b>Мои стримеры</b>", ""]
    for index, streamer in enumerate(streamers, start=1):
        tracking = "отслеживается" if streamer.tracking_enabled else "на паузе"
        permission = PERMISSION_STATUS_LABELS.get(
            streamer.permission_status, streamer.permission_status
        )
        language = f" · язык: {escape(streamer.language)}" if streamer.language else ""
        lines.append(
            f"{index}. <b>{escape(streamer.username)}</b> — {tracking}{language} · "
            f"права: {escape(permission)}"
        )
    lines.append("")
    lines.append(
        "<i>Добавление, пауза и удаление стримеров появятся на этапе 2.</i>"
    )
    return "\n".join(lines)


def banners_text(banners: list[BannerView]) -> str:
    if not banners:
        return (
            "🖼 <b>Баннеры</b>\n\n"
            "Библиотека баннеров пуста.\n\n"
            "Загрузка GIF, картинок и коротких видео прямо в Telegram появится "
            "на этапе 4."
        )

    lines = ["🖼 <b>Баннеры</b>", ""]
    for index, banner in enumerate(banners, start=1):
        flags = ["вкл" if banner.enabled else "выкл"]
        if banner.default_enabled:
            flags.append("по умолчанию")
        lines.append(
            f"{index}. <b>{escape(banner.name)}</b> · {escape(banner.type.upper())} · "
            + " · ".join(flags)
        )
    lines.append("")
    lines.append(
        "<i>Добавление, переименование и удаление баннеров появятся на этапе 4.</i>"
    )
    return "\n".join(lines)


def metadata_text(items: list[MetadataView]) -> str:
    intro = (
        "📝 <b>Описания и хэштеги</b>\n\n"
        "Описания и хэштеги формируются для каждой нарезки. Готовые варианты и "
        "кнопки редактирования появятся в карточке нарезки на этапе 5."
    )
    if not items:
        return intro + "\n\nПока готовых описаний нет."

    lines = [intro, "", "<b>Последние подготовленные описания</b>"]
    for item in items:
        language = escape(item.language) if item.language else "язык не указан"
        description = escape(_shorten(item.description or "описание не задано", 160))
        hashtags = escape(_hashtags_line(item.hashtags))
        lines.append(f"\n<b>Нарезка #{item.clip_id}</b> · {language}\n{description}")
        if hashtags:
            lines.append(hashtags)
    return "\n".join(lines)


def publications_text(
    accounts: Mapping[str, SocialAccountView],
    publications: list[PublicationView],
) -> str:
    lines = ["📤 <b>Публикации</b>", ""]
    for platform in ("tiktok", "instagram"):
        label = PLATFORM_LABELS[platform]
        account = accounts.get(platform)
        if account is None:
            status = ACCOUNT_STATUS_LABELS["disconnected"]
        else:
            status = ACCOUNT_STATUS_LABELS.get(account.connection_status, account.connection_status)
            if account.connection_status == "connected" and account.account_name:
                status += f" ({escape(account.account_name)})"
            else:
                status = escape(status)
        lines.append(f"{label}: {status}")

    lines.append("")
    lines.append(
        "<i>Подключение аккаунтов и публикация появятся на этапе 6. Ролик "
        "публикуется только после вашей явной команды «Подтвердить публикацию».</i>"
    )

    if publications:
        lines.append("")
        lines.append("<b>Последние публикации</b>")
        for item in publications:
            platform = PLATFORM_LABELS.get(item.platform, item.platform)
            status = PUBLICATION_STATUS_LABELS.get(item.status, item.status)
            line = f"• Нарезка #{item.clip_id} · {platform} · {status}"
            if item.status == "failed" and item.error_message:
                line += f": {escape(_shorten(item.error_message, 80))}"
            lines.append(line)
    return "\n".join(lines)
