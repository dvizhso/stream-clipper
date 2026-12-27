"""Сборка текстов и клавиатур разделов из данных приложения."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup

from app.bot import texts
from app.bot.keyboards import control_keyboard, settings_keyboard
from app.context import AppContext
from app.services import content_service
from app.services.settings_service import get_all_settings
from app.services.stats_service import get_stats
from app.services.system_service import get_state


def get_status_view(app: AppContext) -> str:
    with app.session() as session:
        state = get_state(session)
        stats = get_stats(session)
        return texts.status_text(
            is_running=state.is_running,
            stats=stats,
            updated_at=state.updated_at,
            paused_at=state.paused_at,
        )


def get_control_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        state = get_state(session)
        is_running = state.is_running
        paused_at = state.paused_at
    return texts.control_text(is_running, paused_at), control_keyboard(is_running)


def get_settings_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        values = get_all_settings(session)
        default_banner = content_service.get_default_banner_name(session)
    return texts.settings_text(values, default_banner), settings_keyboard(values)


def get_clips_view(app: AppContext) -> str:
    with app.session() as session:
        clips = content_service.list_pending_clips(session)
        stats = get_stats(session)
    return texts.clips_text(clips, total_pending=stats.clips_pending_review)


def get_streamers_view(app: AppContext) -> str:
    with app.session() as session:
        streamers = content_service.list_streamers(session)
    return texts.streamers_text(streamers)


def get_banners_view(app: AppContext) -> str:
    with app.session() as session:
        banners = content_service.list_banners(session)
    return texts.banners_text(banners)


def get_metadata_view(app: AppContext) -> str:
    with app.session() as session:
        items = content_service.list_recent_metadata(session)
    return texts.metadata_text(items)


def get_publications_view(app: AppContext) -> str:
    with app.session() as session:
        accounts = content_service.list_social_accounts(session)
        publications = content_service.list_recent_publications(session)
    return texts.publications_text(accounts, publications)


def get_stats_view(app: AppContext) -> str:
    with app.session() as session:
        stats = get_stats(session)
    return texts.stats_text(stats)
