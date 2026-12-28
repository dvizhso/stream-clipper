"""Тексты интерфейса Telegram-бота.

Весь пользовательский интерфейс — на русском языке. Технические значения
(статусы в БД, ключи настроек) переводятся здесь в понятные русские подписи.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from html import escape
from typing import Any, Mapping

from app.services.clip_service import ClipDetail, PublicationShort
from app.services.content_service import (
    BannerView,
    MetadataView,
    PendingClipView,
    PublicationView,
    SocialAccountView,
    StreamerView,
)
from app.services.publication_service import ApprovedClipPublicationView
from app.services.stats_service import StatsSummary

ACCESS_DENIED_MESSAGE = "⛔ Доступ запрещён. Этот бот доступен только владельцу."
ACCESS_DENIED_CALLBACK = "⛔ Доступ запрещён."

STREAM_STATUS_LABELS: dict[str, str] = {
    "discovered": "обнаружен",
    "awaiting_source": "ожидает источник",
    "pending_analysis": "ожидает анализа",
    "analyzing": "анализируется",
    "analyzed": "проанализирован",
    "pending_render": "ожидает сборки",
    "rendering": "сборка видео",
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
    "youtube": "YouTube Shorts",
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

BANNER_PLACEMENT_LABELS: dict[str, str] = {
    "top_left": "сверху слева",
    "top_right": "сверху справа",
    "center": "по центру",
    "bottom_left": "снизу слева",
    "bottom_right": "снизу справа",
    "fullscreen": "на весь экран",
}

BANNER_TYPE_LABELS: dict[str, str] = {
    "gif": "GIF-анимация",
    "png": "PNG-картинка",
    "jpg": "JPG-картинка",
    "mp4": "MP4-видео",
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
        "В меню — только самое важное: новые нарезки, стримеры, публикации и настройки. "
        "Баннеры, статистика и управление системой — внутри «⚙️ Настройки».\n\n"
        f"Состояние системы: {_state_phrase(is_running)}\n"
        "Выберите раздел в меню ниже или введите команду. /help — справка.\n"
        "Мини-приложение «🎬 Панель» открывается кнопкой слева от поля ввода, когда задан "
        "MINI_APP_URL; видео из него по кнопке приходит в этот чат."
    )


def help_text() -> str:
    return (
        "ℹ️ <b>Помощь</b>\n\n"
        "<b>Основные команды</b>\n"
        "/start — открыть главное меню и запустить обработку\n"
        "/stop — поставить обработку новых задач на паузу\n"
        "/status — показать состояние системы\n"
        "/settings — открыть настройки\n"
        "/help — эта справка\n\n"
        "<b>Стримеры и видео</b>\n"
        "/addstreamer — добавить канал Twitch\n"
        "/streamers — список стримеров и статус прав\n"
        "/removestreamer — открыть список для удаления стримера\n"
        "/banners — библиотека баннеров\n"
        "/addbanner — загрузить новый баннер\n"
        "/removebanner — открыть список для удаления баннера\n\n"
        "<b>Как это работает</b>\n"
        "1. Добавьте стримера и подтвердите права на обработку и распространение его контента "
        "(источник права, монтаж, распространение). Без этого видео не принимаются.\n"
        "2. Отправьте разрешённое видео (до 20 МБ) или прямую ссылку на видеофайл (MP4, MOV, "
        "WEBM и др.) прямо боту в чат — если у вас один стример с подтверждёнными правами, "
        "авто-монтаж запустится сразу. Либо «📡 Мои стримеры» → карточка стримера → "
        "«📤 Загрузить видео». Ссылки на страницы Twitch/YouTube не скачиваются (официальные "
        "API не отдают файлы). Файлы больше 20 МБ положите в папку storage/incoming с именем "
        "«стример__Название.mp4».\n"
        "3. Система сама найдёт яркие моменты, соберёт вертикальные ролики 1080×1920 "
        "(MP4 H.264/AAC), добавит субтитры и баннер.\n"
        "4. В разделе «🎬 Новые нарезки» нажмите «🎬 Новое видео» — бот пришлёт следующую "
        "готовую нарезку (или выберите её в списке). При необходимости измените границы, "
        "кадрирование, субтитры, баннер, описание и хэштеги и одобрите ролик.\n"
        "5. Публикация выполняется только после отдельного подтверждения кнопкой "
        "«✅ Подтвердить публикацию» в разделе «📤 Публикации». Отчёт появится только после "
        "подтверждения от API TikTok, Instagram или YouTube.\n"
        "6. На одну платформу можно подключить несколько аккаунтов: в «📤 Публикации» "
        "звёздочкой отмечен активный аккаунт, его можно переключить кнопкой «🔄 Сделать "
        "активным», а при публикации — выбрать любой подключённый аккаунт.\n"
        "7. Если владелец задал публичный HTTPS-адрес (MINI_APP_URL), слева от поля ввода "
        "появляется кнопка «🎬 Панель» — это мини-приложение Stream Clipper. В нём те же "
        "реальные данные: статистика, нарезки с фильтрами, стримеры и отслеживание, "
        "публикации, настройки и пауза системы. Видео внутри мини-приложения не "
        "воспроизводится: кнопка «📨 Отправить видео в чат» просит бота прислать ролик "
        "в этот личный чат.\n\n"
        "<b>Ограничения платформ</b>\n"
        "• Официальный Twitch API не выдаёт файлы видео — он используется для мониторинга "
        "новых клипов и записей, а файл вы загружаете сами как владелец прав.\n"
        "• TikTok, Instagram и YouTube Shorts публикуют только через официальные API после "
        "подключения аккаунтов и одобрения приложения платформой. Для Instagram нужен "
        "публичный HTTPS-адрес сервера (INSTAGRAM_PUBLIC_MEDIA_BASE_URL). Для YouTube нужно "
        "включить YouTube Data API v3 в Google Cloud и настроить OAuth-согласие.\n"
        "• Субтитры создаются локально, если установлен необязательный faster-whisper; "
        "без него анализ работает по звуку, а ролики собираются без субтитров."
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
        "/start, /stop, /status, /settings, /help, /addstreamer, /streamers, "
        "/removestreamer, /banners, /addbanner, /removebanner, /publications."
    )


def fallback_text() -> str:
    return "Не совсем понял сообщение. Воспользуйтесь кнопками меню или командой /help."


def non_text_text() -> str:
    return (
        "📎 Отправьте видео, файл с видео или прямую ссылку на видеофайл (MP4, MOV, WEBM и др.) "
        "прямо в этот чат — если у вас один стример с подтверждёнными правами, авто-монтаж "
        "запустится сразу. Либо откройте «📡 Мои стримеры» → выберите стримера → "
        "«📤 Загрузить видео». Баннеры (GIF, PNG, "
        "JPG, MP4) загружаются в «⚙️ Настройки» → «🖼 Баннеры» → «➕ Добавить баннер» "
        "(или командой /addbanner).\n"
        "Если вы уже вводите название или текст, сначала завершите ввод или нажмите кнопку "
        "меню, чтобы отменить его."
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
        f"📤 Публикация в Instagram: {_on_off(values['instagram_publishing_enabled'])}\n"
        f"📤 Публикация в YouTube Shorts: {_on_off(values.get('youtube_publishing_enabled', False))}\n\n"
        "<i>Нажмите на кнопку ниже, чтобы изменить значение. Публикация станет "
        "доступна после подключения аккаунтов в разделе «📤 Публикации» и явного "
        "подтверждения по каждой нарезке.</i>"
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
    if key == "youtube_publishing_enabled":
        return f"📤 YouTube: {_on_off(value)}"
    return f"{key}: {value}"


# ---------------------------------------------------------------------------
# Разделы меню
# ---------------------------------------------------------------------------


def clips_text(clips: list[PendingClipView], total_pending: int) -> str:
    if not clips:
        return (
            "🎬 <b>Новые нарезки</b>\n\n"
            "Пока новых нарезок нет. Чтобы они появились, отправьте видео боту в чат "
            "(при одном стримере с подтверждёнными правами) или через «📡 Мои стримеры» → "
            "«📤 Загрузить видео» — запустится авто-монтаж.\n\n"
            "Когда система смонтирует ролик, он появится здесь и придёт вам в чат автоматически."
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
        "<i>Нажмите «🎬 Новое видео», чтобы получить следующую готовую нарезку, или "
        "выберите нарезку в списке, чтобы посмотреть видео, отредактировать оформление, "
        "одобрить или отклонить её.</i>"
    )
    return "\n".join(lines)


def streamers_text(streamers: list[StreamerView]) -> str:
    if not streamers:
        return (
            "📡 <b>Мои стримеры</b>\n\n"
            "Пока ни один стример не добавлен.\n\n"
            "Нажмите «➕ Добавить стримера» или отправьте /addstreamer. После добавления "
            "обязательно подтвердите права на обработку и распространение контента — "
            "без этого видео стримера не принимаются."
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
        "<i>Нажмите на стримера, чтобы открыть карточку: права, загрузка видео, "
        "пауза и удаление.</i>"
    )
    return "\n".join(lines)


def banners_text(banners: list[BannerView]) -> str:
    if not banners:
        return (
            "🖼 <b>Баннеры</b>\n\n"
            "Библиотека баннеров пуста.\n\n"
            "Нажмите «➕ Добавить баннер» или отправьте /addbanner. Поддерживаются "
            "GIF, PNG, JPG и короткие MP4-видео."
        )

    lines = ["🖼 <b>Баннеры</b>", ""]
    for index, banner in enumerate(banners, start=1):
        flags = ["вкл" if banner.enabled else "выкл"]
        if banner.default_enabled:
            flags.append("по умолчанию")
        placement = BANNER_PLACEMENT_LABELS.get(banner.placement, banner.placement)
        lines.append(
            f"{index}. <b>{escape(banner.name)}</b> · {escape(banner.type.upper())} · "
            + " · ".join(flags)
            + f" · {escape(placement)}"
        )
    lines.append("")
    lines.append(
        "<i>Нажмите на баннер, чтобы изменить размещение, включить/отключить, "
        "назначить баннером по умолчанию или удалить.</i>"
    )
    return "\n".join(lines)


def metadata_text(items: list[MetadataView]) -> str:
    intro = (
        "📝 <b>Описания и хэштеги</b>\n\n"
        "Описания и хэштеги формируются для каждой нарезки автоматически по шаблонам "
        "(English/Deutsch) и категории момента. Изменить описание, выбрать другой вариант, "
        "перегенерировать текст или задать свои хэштеги можно в карточке нарезки: "
        "«🎬 Новые нарезки» → нарезка → «📝 Описание и хэштеги»."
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
    accounts: Mapping[str, Sequence[SocialAccountView]],
    publications: list[PublicationView],
) -> str:
    lines = ["📤 <b>Публикации</b>", ""]
    for platform in ("tiktok", "instagram", "youtube"):
        label = PLATFORM_LABELS[platform]
        platform_accounts = [
            account
            for account in (accounts.get(platform) or [])
            if account.connection_status != "disconnected"
        ]
        if not platform_accounts:
            lines.append(f"{label}: {ACCOUNT_STATUS_LABELS['disconnected']}")
            continue
        lines.append(f"<b>{label}</b> — аккаунтов: {len(platform_accounts)}")
        for account in platform_accounts:
            status = ACCOUNT_STATUS_LABELS.get(account.connection_status, account.connection_status)
            name = escape(account.account_name) if account.account_name else "без имени"
            marker = " ⭐ активный" if account.is_active and account.connection_status == "connected" else ""
            lines.append(f"  • {name} — {escape(status)}{marker}")

    lines.append("")
    lines.append(
        "<i>Подключение аккаунтов — кнопками ниже (официальная авторизация платформы). "
        "На одну платформу можно добавить несколько аккаунтов и переключать активный "
        "кнопкой «🔄 Сделать активным». Нарезка публикуется только после отдельного "
        "подтверждения кнопкой «✅ Подтвердить публикацию».</i>"
    )

    if publications:
        lines.append("")
        lines.append("<b>Последние публикации</b>")
        for item in publications:
            platform = PLATFORM_LABELS.get(item.platform, item.platform)
            status = PUBLICATION_STATUS_LABELS.get(item.status, item.status)
            account = f" ({escape(item.account_name)})" if item.account_name else ""
            line = f"• Нарезка #{item.clip_id} · {platform}{account} · {status}"
            if item.status == "failed" and item.error_message:
                line += f": {escape(_shorten(item.error_message, 80))}"
            elif item.status == "published" and item.external_url:
                line += f" — {escape(item.external_url)}"
            lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Стримеры: добавление, карточка, права, загрузка видео
# ---------------------------------------------------------------------------


def streamer_add_prompt(twitch_configured: bool) -> str:
    text = (
        "➕ <b>Добавление стримера</b>\n\n"
        "Отправьте имя канала Twitch, например: <code>streamer_name</code>\n"
        "Можно вставить ссылку вида https://www.twitch.tv/streamer_name.\n\n"
    )
    if twitch_configured:
        text += (
            "Канал будет проверен через официальный Twitch API. После добавления нужно "
            "заполнить и подтвердить права на использование контента."
        )
    else:
        text += (
            "⚠️ Twitch API пока не настроен (нет TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET), "
            "поэтому канал будет добавлен без проверки и автоматический мониторинг работать "
            "не будет. Загружать свои разрешённые видео можно вручную. Для отмены нажмите "
            "кнопку ниже."
        )
    return text


def streamer_card_text(streamer: StreamerView, twitch_configured: bool) -> str:
    tracking = "включено" if streamer.tracking_enabled else "выключено (на паузе)"
    permission = PERMISSION_STATUS_LABELS.get(streamer.permission_status, streamer.permission_status)
    editing = "да" if streamer.editing_allowed else "нет"
    redistribution = "да" if streamer.redistribution_allowed else "нет"
    twitch = escape(streamer.twitch_id) if streamer.twitch_id else "не определён"
    source = escape(streamer.permission_source) if streamer.permission_source else "не указан"
    notes = escape(streamer.permission_notes) if streamer.permission_notes else "нет"
    verified = format_dt(streamer.permission_verified_at) if streamer.permission_verified_at else "—"
    twitch_note = (
        "Twitch API настроен: мониторинг новых клипов и записей работает по расписанию."
        if twitch_configured
        else "Twitch API не настроен: автоматический мониторинг канала недоступен, но загрузка "
        "разрешённых видео вручную работает."
    )
    lines = [
        f"📡 <b>Стример {escape(streamer.username)}</b>",
        "",
        f"Канал: {escape(streamer.channel_url)}",
        f"Twitch ID: {twitch}",
        f"Отслеживание: {tracking}",
        "",
        "<b>Права на контент</b>",
        f"Статус: <b>{escape(permission)}</b>",
        f"Источник права: {source}",
        f"Монтаж (обработка) разрешён: {editing}",
        f"Распространение (публикация) разрешено: {redistribution}",
        f"Подтверждено: {verified}",
        f"Заметки: {notes}",
        "",
        "<i>Обработка видео разрешена только при статусе «подтверждено», заполненном "
        "источнике права и обоих разрешениях (монтаж и распространение).</i>",
        "",
        twitch_note,
    ]
    return "\n".join(lines)


def streamer_source_prompt(username: str) -> str:
    return (
        f"✏️ <b>Источник права — {escape(username)}</b>\n\n"
        "Опишите, кто и чем подтвердил разрешение на использование контента: например, "
        "«письменное разрешение автора в Telegram @name от 27.12.2026» или «договор №1». "
        "Максимум 255 символов.\n\n"
        "После изменения источника статус прав нужно подтвердить заново."
    )


def streamer_notes_prompt(username: str) -> str:
    return (
        f"📝 <b>Заметки — {escape(username)}</b>\n\n"
        "Отправьте заметку об условиях разрешения (срок, площадки, ограничения). "
        "Максимум 2000 символов."
    )


def streamer_upload_prompt(streamer_name: str, incoming_dir: str) -> str:
    return (
        f"📤 <b>Загрузка видео — {escape(streamer_name)}</b>\n\n"
        "Отправьте одно видео:\n"
        "• как видео или файл (MP4, MOV, MKV, WEBM, M4V, AVI и др.);\n"
        "• или публичную http(s)-ссылку на файл (MP4, MOV, WEBM и др.; страницы Twitch/YouTube "
        "не подходят — официальные API не отдают видеофайлы).\n\n"
        "Совет: видео или прямую ссылку можно просто отправить боту в чат без выбора стримера — "
        "если у вас один стример с подтверждёнными правами, авто-монтаж запустится сразу.\n\n"
        "Подпись к видео (caption) станет названием потока. Если отправить файл документом, "
        "он не будет сжат Telegram.\n\n"
        "⚠️ Ограничения Telegram: через Bot API обычно можно скачать файл до 20 МБ "
        "(до 2 ГБ — при собственном Bot API-сервере). Большие записи положите в папку "
        f"<code>{escape(incoming_dir)}</code> с именем <code>{escape(streamer_name)}__Название.mp4</code> "
        "— система подхватит их автоматически.\n\n"
        "После загрузки видео будет поставлено в очередь: анализ → сборка → проверка."
    )


def streamer_delete_confirm_text(streamer: StreamerView) -> str:
    return (
        f"🗑 <b>Удалить стримера {escape(streamer.username)}?</b>\n\n"
        "Вместе со стримером из базы будут удалены все его потоки, моменты, нарезки и "
        "записи о публикациях, а также файлы источников и готовых нарезок в storage. "
        "Библиотека баннеров и подключённые аккаунты сохранятся.\n\n"
        "Если по стримеру прямо сейчас идёт анализ, сборка или публикация, удаление "
        "будет отклонено. Это действие нельзя отменить."
    )


def twitch_poll_summary(
    *, new_items: int, checked: int, titles: list[str], errors: list[str], awaiting: int = 0
) -> str:
    lines = ["🔄 <b>Проверка Twitch завершена</b>", ""]
    lines.append(f"Проверено каналов: {checked}")
    lines.append(f"Новых материалов: {new_items}")
    if titles:
        lines.append("")
        for title in titles[:10]:
            lines.append(f"• {escape(title)}")
        if len(titles) > 10:
            lines.append(f"… и ещё {len(titles) - 10}")
    if new_items or awaiting:
        lines.append("")
        lines.append(
            "Официальный Twitch API не выдаёт файлы видео, поэтому новые материалы "
            "сохранены со статусом «ожидает источник». Загрузите разрешённое видео в "
            "карточке стримера или положите файл в storage/incoming с именем "
            "«стример__Название.mp4»."
        )
    if errors:
        lines.append("")
        lines.append("<b>Предупреждения</b>")
        for error in errors[:5]:
            lines.append(f"• {escape(error)}")
    if not new_items and not errors:
        lines.append("")
        lines.append("Новых клипов и записей не найдено.")
    return "\n".join(lines)


def video_accepted_text(streamer_name: str, stream_id: int, title: str) -> str:
    return (
        "✅ <b>Видео принято</b>\n\n"
        f"Стример: {escape(streamer_name)}\n"
        f"Название: {escape(title)}\n"
        f"Поток #{stream_id} поставлен в очередь на анализ.\n\n"
        "Когда появятся готовые нарезки, бот пришлёт уведомление, а также они будут "
        "доступны в разделе «🎬 Новые нарезки»."
    )


# ---------------------------------------------------------------------------
# Баннеры
# ---------------------------------------------------------------------------


def banner_add_prompt() -> str:
    return (
        "➕ <b>Добавление баннера</b>\n\n"
        "Отправьте файл баннера:\n"
        "• GIF-анимацию (как GIF или файлом);\n"
        "• PNG или JPG (чтобы PNG не сжимался, отправьте его файлом/документом);\n"
        "• короткое MP4-видео.\n\n"
        "Максимум 50 МБ. Формат проверяется по содержимому файла. После загрузки нужно "
        "будет ввести название."
    )


def banner_name_prompt(detected_type: str) -> str:
    label = BANNER_TYPE_LABELS.get(detected_type, detected_type.upper())
    return (
        "🏷 <b>Название баннера</b>\n\n"
        f"Файл принят: {escape(label)}. Введите название баннера (до 100 символов), "
        "например: «Подписка на канал»."
    )


def banner_card_text(banner: BannerView) -> str:
    placement = BANNER_PLACEMENT_LABELS.get(banner.placement, banner.placement)
    size = "—"
    if banner.file_size_bytes:
        size = f"{banner.file_size_bytes / 1024:.0f} КБ"
        if banner.file_size_bytes >= 1024 * 1024:
            size = f"{banner.file_size_bytes / (1024 * 1024):.1f} МБ"
    lines = [
        f"🖼 <b>Баннер «{escape(banner.name)}»</b>",
        "",
        f"Формат: {escape(BANNER_TYPE_LABELS.get(banner.type, banner.type.upper()))}",
        f"Размер файла: {size}",
        f"Размещение: {escape(placement)}",
        f"Состояние: {'включён' if banner.enabled else 'отключён'}",
        f"По умолчанию: {'да' if banner.default_enabled else 'нет'}",
        "",
        "<i>Баннер по умолчанию автоматически назначается новым нарезкам. Для конкретной "
        "нарезки баннер и размещение можно изменить в её карточке до одобрения. "
        "Отключённый баннер не используется при сборке.</i>",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Карточка нарезки
# ---------------------------------------------------------------------------


def clip_video_caption(detail: ClipDetail) -> str:
    category = CATEGORY_LABELS.get(detail.category or "", detail.category or "")
    parts = [f"🎬 Нарезка #{detail.id} · {escape(detail.streamer_name)}"]
    score_line = f"Оценка: {detail.score}/100"
    if category:
        score_line += f" · {escape(category)}"
    parts.append(score_line)
    if detail.duration:
        parts.append(f"Длительность: {format_duration(detail.duration)}")
    return "\n".join(parts)


def _clip_status_hint(status: str) -> str:
    if status == "ready_for_review":
        return (
            "Проверьте видео. Можно изменить границы фрагмента, кадрирование, субтитры, "
            "баннер, описание и хэштеги, затем одобрить или отклонить нарезку."
        )
    if status == "awaiting_approval":
        return "Нарезка ожидает вашего решения: одобрите или отклоните её."
    if status == "pending_render":
        return (
            "⏳ Сборка видео запланирована или уже идёт. После завершения бот пришлёт "
            "уведомление, а карточка обновится по кнопке «🔄 Обновить»."
        )
    if status == "rendering":
        return "⏳ Видео собирается. Дождитесь уведомления о готовности."
    if status == "failed":
        return (
            "⚠️ Сборка видео не удалась. Исправьте причину (например, установите FFmpeg или "
            "загрузите источник заново) и нажмите «🔁 Повторить сборку»."
        )
    if status == "approved":
        return (
            "✅ Нарезка одобрена. Теперь её можно опубликовать (потребуется отдельное "
            "подтверждение) или сохранить без публикации."
        )
    if status == "saved_without_publishing":
        return "💾 Нарезка сохранена без публикации. При желании её можно опубликовать позже."
    if status == "ready_to_publish":
        return "⏳ Публикация подтверждена и ожидает выполнения."
    if status == "publishing":
        return "⏳ Идёт публикация. Итог появится только после подтверждения платформой."
    if status == "publishing_failed":
        return (
            "⚠️ Публикация не удалась. Причина и кнопка повторного подтверждения — "
            "в разделе «📤 Публикации»."
        )
    if status == "published":
        return "✅ Публикация подтверждена платформой."
    if status == "rejected":
        return "❌ Нарезка отклонена и не будет опубликована."
    return ""


def clip_card_text(detail: ClipDetail, publications: list[PublicationShort] | None = None) -> str:
    category = CATEGORY_LABELS.get(detail.category or "", detail.category or "не определена")
    status_label = STREAM_STATUS_LABELS.get(detail.status, detail.status)
    lines = [
        f"🎬 <b>Нарезка #{detail.id}</b>",
        f"Стример: {escape(detail.streamer_name)}",
        f"Статус: <b>{escape(status_label)}</b>",
        f"Оценка: <b>{detail.score}/100</b> · {escape(category)}",
    ]
    if detail.duration:
        lines.append(f"Длительность: {format_duration(detail.duration)}")
    if detail.source_start is not None and detail.source_end is not None:
        lines.append(
            f"Фрагмент источника: {detail.source_start:.1f}–{detail.source_end:.1f} сек"
        )
    if detail.error_message:
        lines.append(f"⚠️ Ошибка: {escape(_shorten(detail.error_message, 400))}")

    components = (detail.score_details or {}).get("components") if detail.score_details else None
    if isinstance(components, dict) and components:
        parts = []
        for key, label in (
            ("emotion", "эмоции"),
            ("unexpectedness", "неожиданность"),
            ("context", "контекст"),
            ("narrative", "сюжет"),
            ("short_form", "формат"),
        ):
            if key in components:
                parts.append(f"{label} {components[key]}/20")
        if parts:
            lines.append("Сигналы: " + " · ".join(escape(part) for part in parts))

    hint = _clip_status_hint(detail.status)
    if hint:
        lines.extend(["", hint])

    if detail.explanation:
        lines.extend(["", "<b>Почему выбран момент</b>", escape(detail.explanation)])

    lines.extend(["", "<b>Оформление</b>"])
    crop = CROP_TEMPLATE_NAMES.get(detail.crop_template, detail.crop_template)
    lines.append(f"Кадрирование: {escape(crop)}")
    style = SUBTITLE_STYLE_NAMES.get(detail.subtitle_style, detail.subtitle_style)
    subtitles = "вкл" if detail.subtitles_enabled else "выкл"
    if detail.subtitles_enabled and not detail.has_transcript_segments:
        subtitles += " (распознанной речи нет — субтитры не добавляются)"
    lines.append(f"Субтитры: {subtitles}, стиль «{escape(style)}»")
    if detail.banner_id and detail.banner_name:
        placement = BANNER_PLACEMENT_LABELS.get(detail.banner_placement, detail.banner_placement)
        lines.append(
            f"Баннер: {escape(detail.banner_name)} ({escape(placement)}, "
            f"{detail.banner_start_seconds or 0:.1f}–"
            f"{(detail.banner_start_seconds or 0) + (detail.banner_duration or 3.0):.1f} сек)"
        )
    else:
        lines.append("Баннер: без баннера")

    lines.extend(["", "<b>Описание</b>"])
    if detail.description:
        lines.append(escape(detail.description))
    else:
        lines.append("<i>описание не задано</i>")
    if detail.hashtags:
        lines.append(escape(_hashtags_line(detail.hashtags)))
    else:
        lines.append("<i>хэштеги не заданы</i>")
    if detail.alternative_descriptions:
        lines.append(f"<i>Других вариантов описания: {len(detail.alternative_descriptions)}</i>")

    if publications:
        lines.extend(["", "<b>Публикации</b>"])
        for item in publications:
            label = PLATFORM_LABELS.get(item.platform, item.platform)
            pub_status = PUBLICATION_STATUS_LABELS.get(item.status, item.status)
            line = f"• {label}: {pub_status}"
            if item.external_url:
                line += f" — {escape(item.external_url)}"
            if item.status == "failed" and item.error_message:
                line += f" ({escape(_shorten(item.error_message, 200))})"
            lines.append(line)
    return "\n".join(lines)


def clip_reject_confirm_text(detail: ClipDetail) -> str:
    return (
        f"❌ <b>Отклонить нарезку #{detail.id}?</b>\n\n"
        "Нарезка не будет опубликована, а её видеофайл останется в storage/clips. "
        "Отменить отклонение нельзя."
    )


def clip_metadata_text(detail: ClipDetail) -> str:
    language = detail.metadata_language or "не указан"
    description = escape(detail.description) if detail.description else "<i>не задано</i>"
    tags = escape(_hashtags_line(detail.hashtags)) if detail.hashtags else "<i>не заданы</i>"
    lines = [
        f"📝 <b>Описание и хэштеги — нарезка #{detail.id}</b>",
        "",
        f"Язык: {escape(language)}",
        f"Вариантов описания в запасе: {len(detail.alternative_descriptions)}",
        "",
        "<b>Описание</b>",
        description,
        "",
        "<b>Хэштеги</b>",
        tags,
        "",
        "<i>Описание и хэштеги попадут в подпись при публикации. Для TikTok подпись "
        "ограничивается 150 символами (описание сокращается, хэштеги сохраняются по "
        "возможности), для Instagram — 2200 символами, для YouTube Shorts описание — "
        "5000 символами (название ролика до 100 символов и метка #Shorts формируются "
        "автоматически).</i>",
    ]
    return "\n".join(lines)


def clip_banner_select_text(detail: ClipDetail, banners: list[BannerView]) -> str:
    lines = [
        f"🖼 <b>Баннер для нарезки #{detail.id}</b>",
        "",
        f"Сейчас: {escape(detail.banner_name) if detail.banner_name else 'без баннера'}",
        "",
    ]
    if not banners:
        lines.append(
            "В библиотеке пока нет включённых баннеров. Добавьте баннер в разделе «🖼 Баннеры»."
        )
    else:
        lines.append("Выберите баннер из списка ниже или отключите баннер для этой нарезки.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Публикации
# ---------------------------------------------------------------------------


def publication_status_line(
    platform: str,
    status: str | None,
    error: str | None,
    *,
    enabled: bool,
    connected: bool,
    account_name: str | None = None,
    accounts_count: int = 0,
) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    if status is None:
        state = "ещё не публиковалась"
    else:
        state = PUBLICATION_STATUS_LABELS.get(status, status)
    account_part = ""
    if account_name:
        account_part = f" (аккаунт: {escape(account_name)}"
        if accounts_count > 1:
            account_part += f", всего аккаунтов: {accounts_count}"
        account_part += ")"
    line = f"• {label}{account_part}: <b>{escape(state)}</b>"
    if status not in ("published",):
        reasons = []
        if not enabled:
            reasons.append("публикация отключена в настройках")
        if not connected:
            reasons.append("аккаунт не подключён")
        if reasons:
            line += f" — {', '.join(reasons)}"
    if error and status in ("failed", "publishing_failed"):
        line += f"\n  Причина: {escape(_shorten(error, 300))}"
    return line


def publication_clip_text(view: ApprovedClipPublicationView) -> str:
    status_label = STREAM_STATUS_LABELS.get(view.clip_status, view.clip_status)
    lines = [
        f"📤 <b>Публикация нарезки #{view.clip_id}</b>",
        "",
        f"Стример: {escape(view.streamer_name)}",
        f"Оценка: {view.score}/100",
        f"Статус нарезки: {escape(status_label)}",
    ]
    if view.duration:
        lines.append(f"Длительность: {format_duration(view.duration)}")
    lines.append("")
    for platform in ("tiktok", "instagram", "youtube"):
        options = view.accounts_for(platform)
        active = next((item for item in options if item.is_active), None) or (
            options[0] if options else None
        )
        lines.append(
            publication_status_line(
                platform,
                view.status_for(platform),
                view.error_for(platform),
                enabled=view.enabled_for(platform),
                connected=view.connected_for(platform),
                account_name=active.account_name if active is not None else None,
                accounts_count=len(options),
            )
        )
        if len(options) > 1:
            for option in options:
                marker = " ⭐" if option.is_active else ""
                if option.publication_status is None:
                    state = "ещё не публиковалась"
                else:
                    state = PUBLICATION_STATUS_LABELS.get(
                        option.publication_status, option.publication_status
                    )
                lines.append(f"  – {escape(option.account_name)}{marker}: {escape(state)}")
    lines.extend(
        [
            "",
            "<i>Нажмите на кнопку платформы (или конкретного аккаунта), чтобы перейти к экрану "
            "подтверждения. Публикация начнётся только после нажатия «✅ Подтвердить публикацию».</i>",
        ]
    )
    return "\n".join(lines)


def publication_confirm_text(
    view: ApprovedClipPublicationView,
    platform: str,
    caption: str,
    *,
    paused: bool,
    account_name: str | None = None,
    status: str | None = None,
) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    current_status = status if status is not None else view.status_for(platform)
    retry = ""
    if current_status == "failed":
        retry = (
            f"\n⚠️ Предыдущая попытка публикации в {label} не удалась. Прежде чем повторять, "
            "проверьте аккаунт платформы вручную: возможно, видео уже там.\n"
        )
    pause_note = (
        "\n⏸ Система сейчас на паузе. Публикация начнётся после возобновления (/start).\n"
        if paused
        else ""
    )
    if platform == "tiktok":
        detail = (
            "Ролик будет отправлен напрямую через официальный Content Posting API. "
            "Публикация считается успешной только после статуса PUBLISH_COMPLETE от TikTok; "
            "уровень приватности зависит от настроек приложения и аккаунта (по умолчанию "
            "SELF_ONLY)."
        )
    elif platform == "instagram":
        detail = (
            "Ролик будет опубликован как Reels через официальный Instagram Graph API. "
            "Instagram должен иметь возможность скачать видео по публичной HTTPS-ссылке "
            "(INSTAGRAM_PUBLIC_MEDIA_BASE_URL)."
        )
    else:
        detail = (
            "Ролик будет загружен как YouTube Shorts через официальный YouTube Data API v3. "
            "Название и описание с меткой #Shorts формируются автоматически; приватность "
            "задаётся параметром YOUTUBE_PRIVACY_STATUS (по умолчанию private). Публикация "
            "считается успешной только после того, как YouTube вернёт ID видео."
        )
    target = f"Нарезка #{view.clip_id} → <b>{escape(label)}</b>"
    if account_name:
        target += f"\nАккаунт: <b>{escape(account_name)}</b>"
    return (
        f"⚠️ <b>Подтверждение публикации</b>\n\n"
        f"{target}\n"
        f"{retry}{pause_note}\n"
        f"<b>Подпись к публикации</b>\n{escape(caption or '(пустая подпись)')}\n\n"
        f"<i>{escape(detail)}</i>\n\n"
        "Нажимая «✅ Подтвердить публикацию», вы подтверждаете, что проверили ролик, "
        "описание и права на публикацию. Это отдельное подтверждение после одобрения "
        "нарезки. После отправки отменить публикацию из бота нельзя — удаление возможно "
        "только вручную в приложении платформы."
    )


def platform_not_configured_text(platform: str, missing: str) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    return (
        f"{label} не настроен для подключения аккаунта.\n\n"
        f"Заполните в .env: {missing}\n"
        "Создайте приложение в панели разработчика платформы, добавьте redirect URI из "
        "настроек и перезапустите бота. Подробная инструкция — в README."
    )


def oauth_connect_text(platform: str, url: str) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    hint = ""
    if platform == "youtube":
        hint = (
            "\n<b>Для YouTube</b>: в Google Cloud включите YouTube Data API v3, настройте "
            "OAuth consent screen (тип External; пока приложение в режиме тестирования, "
            "добавьте свой Google-аккаунт в Test users) и добавьте redirect URI "
            "YOUTUBE_REDIRECT_URI в Authorized redirect URIs OAuth-клиента.\n"
        )
    return (
        f"🔗 <b>Подключение {label}</b>\n\n"
        "1. Нажмите кнопку «Открыть страницу авторизации» ниже.\n"
        "2. Войдите в аккаунт и разрешите доступ.\n"
        "3. После подтверждения платформа вернёт вас на локальный адрес сервера — "
        "увидите страницу «Аккаунт подключён».\n"
        "4. Вернитесь в Telegram и нажмите «🔄 Обновить» в разделе «📤 Публикации».\n"
        f"{hint}\n"
        "<i>Ссылка действует 20 минут и может быть использована один раз. Токены "
        "хранятся в базе в зашифрованном виде. Чтобы подключить ещё один аккаунт этой "
        "платформы, снова нажмите «➕ Добавить аккаунт» — прежние аккаунты сохранятся.</i>"
    )
