"""Мониторинг разрешённых стримеров через официальный Twitch API."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select

from app.context import AppContext
from app.integrations.twitch import TwitchClient, TwitchError
from app.models import Stream, Streamer

logger = logging.getLogger(__name__)

MAX_NEW_ITEMS_PER_RUN = 30
AWAITING_SOURCE_NOTE = (
    "Материал найден через официальный Twitch API. Прямую ссылку на файл Twitch API "
    "не выдаёт: загрузите разрешённое видео в боте или в папку storage/incoming."
)


@dataclass
class DiscoveryResult:
    configured: bool
    checked_streamers: int = 0
    new_items: int = 0
    new_titles: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _source_exists(session, streamer_id: int, source_id: str, source_type: str) -> bool:
    return (
        session.scalar(
            select(Stream.id).where(
                Stream.streamer_id == streamer_id,
                Stream.source_id == source_id,
                Stream.source_type == source_type,
            )
        )
        is not None
    )


async def discover_twitch(ctx: AppContext, client: TwitchClient | None = None) -> DiscoveryResult:
    """Проверяет отслеживаемых стримеров и сохраняет новые VOD/клипы как awaiting_source."""
    settings = ctx.settings
    if client is None and not settings.twitch_configured:
        return DiscoveryResult(configured=False, errors=["Twitch не настроен: заполните TWITCH_CLIENT_ID и TWITCH_CLIENT_SECRET."])

    result = DiscoveryResult(configured=True)
    own_client = client is None
    if own_client:
        client = TwitchClient(
            settings.twitch_client_id or "",
            settings.twitch_client_secret.get_secret_value() if settings.twitch_client_secret else "",
            base_url=settings.twitch_api_base_url,
        )
    try:
        with ctx.session() as session:
            streamers = list(
                session.scalars(
                    select(Streamer).where(Streamer.tracking_enabled.is_(True)).order_by(Streamer.id.asc())
                ).all()
            )
        for streamer in streamers:
            if result.new_items >= MAX_NEW_ITEMS_PER_RUN:
                break
            result.checked_streamers += 1
            try:
                await _check_streamer(ctx, client, streamer.id, result)
            except TwitchError as exc:
                message = str(exc)
                logger.warning("Twitch discovery failed for %s: %s", streamer.username, message)
                result.errors.append(f"{streamer.username}: {message}")
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unexpected Twitch discovery error for %s", streamer.username)
                result.errors.append(f"{streamer.username}: внутренняя ошибка ({type(exc).__name__})")
    finally:
        if own_client:
            await client.close()
    return result


async def _check_streamer(ctx: AppContext, client: TwitchClient, streamer_id: int, result: DiscoveryResult) -> None:
    with ctx.session() as session:
        streamer = session.get(Streamer, streamer_id)
        if streamer is None or not streamer.tracking_enabled:
            return
        twitch_id = streamer.twitch_id
        username = streamer.username

    if not twitch_id:
        user = await client.get_user_by_login(username)
        if user is None:
            raise TwitchError(f"канал {username} не найден на Twitch")
        with ctx.session() as session:
            streamer = session.get(Streamer, streamer_id)
            if streamer is not None:
                twitch_id = user["id"]
                streamer.twitch_id = twitch_id
                if not streamer.twitch_id:
                    raise TwitchError("не удалось сохранить Twitch ID")
        if not twitch_id:
            return

    # Сначала клипы, затем архивные VOD; ошибка одного метода не отменяет другой
    items: list[tuple[str, dict]] = []
    try:
        clips = await client.get_clips(twitch_id, first=10)
        items.extend(("clip", clip) for clip in clips)
    except TwitchError as exc:
        result.errors.append(f"{username} (клипы): {exc}")
    try:
        videos = await client.get_videos(twitch_id, first=5)
        items.extend(("vod", video) for video in videos)
    except TwitchError as exc:
        result.errors.append(f"{username} (VOD): {exc}")

    with ctx.session() as session:
        streamer = session.get(Streamer, streamer_id)
        if streamer is None:
            return
        for source_type, item in items:
            if result.new_items >= MAX_NEW_ITEMS_PER_RUN:
                break
            source_id = item["id"]
            if _source_exists(session, streamer.id, source_id, source_type):
                continue
            stream = Stream(
                streamer_id=streamer.id,
                source_id=source_id,
                source_type=source_type,
                title=item.get("title"),
                source_url=item.get("url"),
                started_at=item.get("created_at"),
                duration_seconds=item.get("duration_seconds"),
                status="awaiting_source",
                error_message=None,
            )
            session.add(stream)
            session.flush()
            result.new_items += 1
            result.new_titles.append(f"{streamer.username}: {item.get('title') or source_id}")
