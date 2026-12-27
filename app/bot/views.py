"""Сборка текстов и клавиатур разделов из данных приложения."""

from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import InlineKeyboardMarkup

from app.bot import texts
from app.bot.keyboards import (
    banner_card_keyboard,
    banners_keyboard,
    clip_banner_select_keyboard,
    clip_card_keyboard,
    clip_metadata_keyboard,
    clips_list_keyboard,
    control_keyboard,
    publications_keyboard,
    settings_keyboard,
    streamer_card_keyboard,
    streamers_keyboard,
)
from app.context import AppContext
from app.services import content_service
from app.services.banner_service import get_banner
from app.services.clip_service import (
    ClipDetail,
    PublicationShort,
    list_publications_for_clip,
    load_clip_detail,
)
from app.services.publication_service import list_clips_for_publication
from app.services.settings_service import get_all_settings
from app.services.stats_service import get_stats
from app.services.system_service import get_state
from app.services.streamer_service import get_streamer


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


def get_clips_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        clips = content_service.list_pending_clips(session)
        failed = content_service.list_failed_clips(session)
        stats = get_stats(session)
    text = texts.clips_text(clips, total_pending=stats.clips_pending_review)
    if failed:
        lines = [text, "", "<b>⚠️ Нарезки с ошибкой сборки</b>"]
        for clip in failed:
            lines.append(
                f"• #{clip.id} · {clip.streamer_name} · "
                f"{texts.STREAM_STATUS_LABELS.get(clip.status, clip.status)}"
            )
        text = "\n".join(lines)
    return text, clips_list_keyboard(clips, failed)


def get_streamers_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        streamers = content_service.list_streamers(session)
    return (
        texts.streamers_text(streamers),
        streamers_keyboard(streamers, app.settings.twitch_configured),
    )


def get_streamer_card_view(app: AppContext, streamer_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    with app.session() as session:
        streamer = get_streamer(session, streamer_id)
        if streamer is None:
            return None
        view = content_service.StreamerView(
            id=streamer.id,
            username=streamer.username,
            channel_url=streamer.channel_url,
            language=streamer.language,
            tracking_enabled=streamer.tracking_enabled,
            permission_status=streamer.permission_status,
            created_at=streamer.created_at,
            twitch_id=streamer.twitch_id,
            permission_source=streamer.permission_source,
            permission_notes=streamer.permission_notes,
            permission_verified_at=streamer.permission_verified_at,
            editing_allowed=streamer.editing_allowed,
            redistribution_allowed=streamer.redistribution_allowed,
        )
    return (
        texts.streamer_card_text(view, app.settings.twitch_configured),
        streamer_card_keyboard(view),
    )


def get_banners_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        banners = content_service.list_banners(session)
    return texts.banners_text(banners), banners_keyboard(banners)


def get_banner_card_view(app: AppContext, banner_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    with app.session() as session:
        banner = get_banner(session, banner_id)
        if banner is None:
            return None
        view = content_service.BannerView(
            id=banner.id,
            name=banner.name,
            type=banner.type,
            enabled=banner.enabled,
            default_enabled=banner.default_enabled,
            placement=banner.placement,
            file_size_bytes=banner.file_size_bytes,
            created_at=banner.created_at,
        )
    return texts.banner_card_text(view), banner_card_keyboard(view)


def get_metadata_view(app: AppContext) -> str:
    with app.session() as session:
        items = content_service.list_recent_metadata(session)
    return texts.metadata_text(items)


def get_publications_view(app: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    with app.session() as session:
        accounts = content_service.list_social_accounts(session)
        publications = content_service.list_recent_publications(session)
        clips = list_clips_for_publication(session)
    text = texts.publications_text(accounts, publications)
    if clips:
        text += f"\n\n<b>Нарезки для публикации</b>\nВыберите нарезку ниже, чтобы открыть экран публикации."
    else:
        text += (
            "\n\n<i>Одобренных нарезок пока нет. Одобрите ролик в «🎬 Новые нарезки», "
            "после чего он появится здесь для публикации.</i>"
        )
    configured = {
        "tiktok": app.settings.tiktok_configured,
        "instagram": app.settings.instagram_configured,
        "youtube": app.settings.youtube_configured,
    }
    return text, publications_keyboard(accounts, clips, configured)


def get_stats_view(app: AppContext) -> str:
    with app.session() as session:
        stats = get_stats(session)
    return texts.stats_text(stats)


@dataclass(frozen=True)
class ClipCardView:
    detail: ClipDetail
    publications: list[PublicationShort]
    text: str
    keyboard: InlineKeyboardMarkup


def get_clip_card(app: AppContext, clip_id: int) -> ClipCardView | None:
    with app.session() as session:
        detail = load_clip_detail(session, clip_id)
        if detail is None:
            return None
        publications = list_publications_for_clip(session, clip_id)
    return ClipCardView(
        detail=detail,
        publications=publications,
        text=texts.clip_card_text(detail, publications),
        keyboard=clip_card_keyboard(detail),
    )


@dataclass(frozen=True)
class MetadataCardView:
    detail: ClipDetail
    text: str
    keyboard: InlineKeyboardMarkup


def get_clip_metadata_view(app: AppContext, clip_id: int) -> MetadataCardView | None:
    with app.session() as session:
        detail = load_clip_detail(session, clip_id)
    if detail is None:
        return None
    return MetadataCardView(
        detail=detail,
        text=texts.clip_metadata_text(detail),
        keyboard=clip_metadata_keyboard(detail),
    )


@dataclass(frozen=True)
class BannerSelectView:
    detail: ClipDetail
    text: str
    keyboard: InlineKeyboardMarkup


def get_clip_banner_select_view(app: AppContext, clip_id: int) -> BannerSelectView | None:
    with app.session() as session:
        detail = load_clip_detail(session, clip_id)
        if detail is None:
            return None
        banners = content_service.list_banners(session)
    return BannerSelectView(
        detail=detail,
        text=texts.clip_banner_select_text(detail, banners),
        keyboard=clip_banner_select_keyboard(detail, banners),
    )
