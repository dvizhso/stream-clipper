"""Тесты базы данных и сервисов: миграции, состояние, настройки, статистика."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import inspect

from app.models import (
    Banner,
    Clip,
    ClipMetadata,
    ClipSettings,
    Moment,
    Publication,
    Stream,
    Streamer,
)
from app.models.base import utcnow
from app.services.content_service import (
    get_default_banner_name,
    list_pending_clips,
    list_recent_metadata,
)
from app.services.settings_service import (
    InvalidSettingValueError,
    UnknownSettingError,
    cycle_setting,
    get_all_settings,
    get_setting,
    set_setting,
)
from app.services.stats_service import get_stats
from app.services.system_service import is_running, set_running

EXPECTED_TABLES = {
    "alembic_version",
    "users",
    "system_state",
    "settings",
    "streamers",
    "streams",
    "moments",
    "clips",
    "clip_settings",
    "metadata",
    "banners",
    "social_accounts",
    "publications",
    "processed_intervals",
    "clip_events",
}


def test_migrations_create_full_schema(ctx):
    tables = set(inspect(ctx.engine).get_table_names())
    assert EXPECTED_TABLES <= tables


def test_system_state_defaults_to_running_and_persists_changes(ctx):
    with ctx.session() as session:
        assert is_running(session) is True

    with ctx.session() as session:
        state = set_running(session, False)
        assert state.is_running is False
        assert state.paused_at is not None

    with ctx.session() as session:
        assert is_running(session) is False

    with ctx.session() as session:
        set_running(session, True)
        assert is_running(session) is True

    with ctx.session() as session:
        from app.models import SystemState

        state = session.get(SystemState, 1)
        assert state is not None
        assert state.is_running is True
        assert state.paused_at is None


def test_settings_defaults_cycle_and_validation(ctx):
    with ctx.session() as session:
        values = get_all_settings(session)

    assert values["twitch_check_interval_minutes"] == 15
    assert values["max_clips_per_day"] == 10
    assert values["min_highlight_score"] == 60
    assert values["max_clip_duration_seconds"] == 60
    assert values["subtitle_language"] == "auto"
    assert values["auto_description"] is True
    assert values["tiktok_publishing_enabled"] is False

    with ctx.session() as session:
        assert cycle_setting(session, "min_highlight_score") == 70
        assert cycle_setting(session, "min_highlight_score") == 80
        assert cycle_setting(session, "min_highlight_score") == 40  # переход по кругу
        assert cycle_setting(session, "auto_description") is False
        assert set_setting(session, "max_clip_duration_seconds", 45) is None

    with ctx.session() as session:
        assert get_setting(session, "min_highlight_score") == 40
        assert get_setting(session, "auto_description") is False
        assert get_setting(session, "max_clip_duration_seconds") == 45

    with ctx.session() as session:
        with pytest.raises(InvalidSettingValueError):
            set_setting(session, "min_highlight_score", 999)
        with pytest.raises(InvalidSettingValueError):
            set_setting(session, "auto_description", "да")
        with pytest.raises(UnknownSettingError):
            set_setting(session, "unknown_key", 1)

    # Некорректное значение, записанное в обход сервиса, заменяется значением по умолчанию
    with ctx.session() as session:
        from app.models import Setting

        row = session.get(Setting, "max_clips_per_day")
        if row is None:
            session.add(Setting(key="max_clips_per_day", value=999999))
        else:
            row.value = 999999
    with ctx.session() as session:
        assert get_setting(session, "max_clips_per_day") == 10


def test_stats_reflect_real_database_rows(ctx):
    now = utcnow()
    started = now - timedelta(seconds=140)

    with ctx.session() as session:
        empty = get_stats(session)
        assert empty.streamers_total == 0
        assert empty.clips_processed == 0
        assert empty.avg_processing_seconds is None

    with ctx.session() as session:
        streamer = Streamer(username="demo", channel_url="https://www.twitch.tv/demo")
        session.add(streamer)
        session.flush()

        stream = Stream(streamer_id=streamer.id, source_id="vod-1", source_type="vod")
        session.add(stream)
        session.flush()

        moment_approved = Moment(
            stream_id=stream.id, start_time=10, end_time=40, category="funny", score=87
        )
        session.add(moment_approved)
        session.flush()

        approved_clip = Clip(
            moment_id=moment_approved.id,
            status="approved",
            file_path="storage/clips/1.mp4",
            duration=30,
            processing_started_at=started,
            processing_finished_at=started + timedelta(seconds=95),
        )
        session.add(approved_clip)
        session.flush()

        moment_pending = Moment(
            stream_id=stream.id, start_time=50, end_time=70, category="reaction", score=75
        )
        session.add(moment_pending)
        session.flush()
        session.add(
            Clip(
                moment_id=moment_pending.id,
                status="ready_for_review",
                processing_started_at=started,
                duration=20,
            )
        )
        session.add(
            Publication(
                clip_id=approved_clip.id,
                platform="tiktok",
                status="failed",
                error_message="Тестовая ошибка",
            )
        )

    with ctx.session() as session:
        stats = get_stats(session)
        assert stats.streamers_total == 1
        assert stats.streams_total == 1
        assert stats.moments_total == 2
        assert stats.clips_total == 2
        assert stats.clips_processed == 1
        assert stats.clips_pending_review == 1
        assert stats.clips_approved == 1
        assert stats.clips_rejected == 0
        assert stats.publications_published == 0
        assert stats.publications_failed == 1
        assert stats.avg_processing_seconds == 95.0

        pending = list_pending_clips(session)
        assert len(pending) == 1
        assert pending[0].streamer_name == "demo"
        assert pending[0].score == 75
        assert pending[0].category == "reaction"
        assert pending[0].status == "ready_for_review"
        assert pending[0].duration == 20


def test_clip_relations_banners_and_metadata(ctx):
    with ctx.session() as session:
        assert get_default_banner_name(session) is None

        banner = Banner(name="Жёлтый баннер", file_path="storage/banners/yellow.gif", type="gif", default_enabled=True)
        session.add(banner)
        session.flush()
        assert get_default_banner_name(session) == "Жёлтый баннер"

        streamer = Streamer(username="demo", channel_url="https://www.twitch.tv/demo")
        session.add(streamer)
        session.flush()
        stream = Stream(streamer_id=streamer.id, source_id="vod-2", source_type="vod")
        session.add(stream)
        session.flush()
        moment = Moment(stream_id=stream.id, start_time=0, end_time=30, category="funny", score=80)
        session.add(moment)
        session.flush()
        clip = Clip(moment_id=moment.id, status="ready_for_review", duration=30)
        session.add(clip)
        session.flush()
        session.add(
            ClipSettings(
                clip_id=clip.id,
                crop_template="facecam_top",
                subtitle_style="dynamic",
                subtitles_enabled=True,
                banner_id=banner.id,
                banner_duration=3,
                banner_start_seconds=0,
            )
        )
        session.add(
            ClipMetadata(
                clip_id=clip.id,
                description="Он не ожидал такого поворота 😂",
                alternative_descriptions=["Второй вариант"],
                hashtags=["twitch", "funny"],
                language="ru",
            )
        )

    with ctx.session() as session:
        items = list_recent_metadata(session)
        assert len(items) == 1
        assert items[0].clip_id == 1
        assert items[0].hashtags == ("twitch", "funny")
        assert get_default_banner_name(session) == "Жёлтый баннер"
