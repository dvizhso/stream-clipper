"""Общие фикстуры тестов."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from app.context import AppContext
from app.services.migrations import run_migrations
from app.services.system_service import get_state
from app.services.user_service import ensure_owner
from app.utils.config import Settings
from app.utils.logging import configure_logging, ensure_storage_dirs

TEST_BOT_TOKEN = "123456789:AAHkTestTokenForLocalBotApiServer_123456"
OWNER_ID = 777000111
STRANGER_ID = 555000222


def make_settings(tmp_path: Path, **overrides) -> Settings:
    """Тестовые настройки с отдельной базой и папкой storage."""
    storage = tmp_path / "storage"
    db_path = tmp_path / "test.db"
    params: dict = {
        "_env_file": None,
        "bot_token": TEST_BOT_TOKEN,
        "owner_telegram_id": OWNER_ID,
        "database_url": "sqlite:///" + db_path.as_posix(),
        "storage_dir": storage,
        "log_level": "WARNING",
    }
    params.update(overrides)
    return Settings(**params)


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture()
def ctx(settings: Settings):
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)

    context = AppContext.create(settings)
    with context.session() as session:
        get_state(session)
        ensure_owner(session, settings.owner_telegram_id)

    try:
        yield context
    finally:
        context.dispose()


def seed_verified_streamer(ctx: AppContext, username: str = "demo") -> int:
    """Создаёт стримера с полностью подтверждёнными правами и возвращает его id."""
    from app.services import streamer_service

    with ctx.session() as session:
        streamer = streamer_service.create_streamer(session, username)
        streamer_service.set_permission_source(session, streamer, "Письменное разрешение автора от 01.01.2026")
        streamer_service.toggle_editing_allowed(session, streamer)
        streamer_service.toggle_redistribution_allowed(session, streamer)
        streamer_service.verify_permission(session, streamer)
        return streamer.id


def seed_ready_clip(
    ctx: AppContext,
    *,
    username: str = "demo",
    status: str = "ready_for_review",
    with_file: bool = True,
    score: int = 77,
    category: str = "funny",
    description: str = "This funny moment broke the chat",
    hashtags: list[str] | None = None,
) -> int:
    """Создаёт стримера, поток, момент и нарезку (по умолчанию готовую к проверке)."""
    from app.models import Clip, ClipMetadata, ClipSettings, Moment, Stream
    from app.services.metadata_service import ensure_metadata_for_clip

    streamer_id = seed_verified_streamer(ctx, username)
    with ctx.session() as session:
        stream = Stream(
            streamer_id=streamer_id, source_id="test-stream-1", title="Тестовый стрим", status="analyzed"
        )
        session.add(stream)
        session.flush()
        moment = Moment(
            stream_id=stream.id,
            start_time=1.0,
            end_time=16.0,
            category=category,
            score=score,
            explanation="Тестовое объяснение выбора момента",
            transcript="chat funny moment",
            language="en",
        )
        session.add(moment)
        session.flush()
        clip = Clip(
            moment_id=moment.id,
            status=status,
            source_start=1.0,
            source_end=16.0,
            duration=15.0,
            file_path=f"clips/clip_placeholder.mp4" if with_file else None,
            thumbnail_path=None,
        )
        session.add(clip)
        session.flush()
        if with_file:
            relative = f"clips/clip_{clip.id}.mp4"
            target = ctx.settings.storage_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"fake-mp4-content" * 128)
            clip.file_path = relative
        session.add(ClipSettings(clip_id=clip.id))
        session.flush()
        ensure_metadata_for_clip(session, clip.id)
        meta = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip.id))
        meta.description = description
        meta.hashtags = hashtags if hashtags is not None else ["funny", "clips"]
        session.flush()
        return clip.id
