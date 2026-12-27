"""Тесты оценки моментов, дедупликации окон и генерации описаний/хэштегов."""

from __future__ import annotations

import pytest

from app.analysis.audio import AudioFrame
from app.analysis.scoring import (
    intervals_overlap,
    score_window,
    select_highlights,
)
from app.analysis.transcript import Segment
from app.metadata.captions import build_caption, generate_metadata, normalize_hashtags
from app.models import Clip, ClipMetadata, ClipSettings, Moment, Stream, Streamer
from app.services import streamer_service
from app.services.metadata_service import (
    caption_for_clip,
    cycle_description,
    ensure_metadata_for_clip,
    set_description,
    set_hashtags,
)


def _frames(duration: float, loud_from: float, loud_to: float) -> list[AudioFrame]:
    frames: list[AudioFrame] = []
    steps = int(duration / 0.5)
    for index in range(steps):
        t = index * 0.5 + 0.25
        loud = loud_from <= t <= loud_to
        frames.append(AudioFrame(t, -3.0 if loud else -45.0))
    return frames


def test_select_highlights_finds_loud_emotional_moment():
    frames = _frames(35.0, 20.0, 35.0)
    segments = [Segment(21.0, 34.0, "WOW! That was crazy! What a clutch win! No way!")]
    choices, best = select_highlights(
        frames=frames,
        segments=segments,
        duration=35.0,
        target_duration=60.0,
        min_score=40,
        max_clips=3,
    )
    assert best is not None and best >= 40
    assert len(choices) == 1
    choice = choices[0]
    assert 0.0 <= choice.start < choice.end <= 35.0
    assert choice.category in {
        "funny", "unexpected", "emotional", "gameplay", "argument", "victory",
        "defeat", "statement", "answer", "reaction", "chat", "other",
    }
    assert set(choice.components) == {"emotion", "unexpectedness", "context", "narrative", "short_form"}
    for name, value in choice.components.items():
        assert 0.0 <= value <= 20.0, name
    assert 0 <= choice.total <= 100
    assert choice.explanation.strip(), "у момента должно быть объяснение выбора"
    assert choice.category in choice.explanation or "оцен" in choice.explanation.lower() or len(choice.explanation) > 10


def test_select_highlights_deduplicates_processed_intervals():
    frames = _frames(35.0, 20.0, 35.0)
    segments = [Segment(21.0, 34.0, "WOW! That was crazy! What a clutch win! No way!")]
    choices, best = select_highlights(
        frames=frames,
        segments=segments,
        duration=35.0,
        target_duration=60.0,
        min_score=40,
        max_clips=3,
        excluded_intervals=[(0.0, 35.0)],
    )
    assert choices == []
    assert best is None


def test_select_highlights_respects_min_score_and_max_clips():
    frames = _frames(60.0, 5.0, 20.0) + _frames(0.0, 0.0, 0.0)  # ровный фон без громких участков
    frames.sort(key=lambda f: f.time)
    choices, best = select_highlights(
        frames=frames,
        segments=[],
        duration=60.0,
        target_duration=15.0,
        min_score=95,
        max_clips=1,
    )
    assert choices == []
    assert best is None or best < 95


def test_select_highlights_returns_no_more_than_max_clips():
    frames = _frames(120.0, 10.0, 120.0)
    segments = [
        Segment(10.0, 22.0, "WOW! No way! That was insane! What a crazy clutch!"),
        Segment(40.0, 52.0, "WOW! No way! That was insane! What a crazy clutch!"),
        Segment(70.0, 82.0, "WOW! No way! That was insane! What a crazy clutch!"),
        Segment(100.0, 112.0, "WOW! No way! That was insane! What a crazy clutch!"),
    ]
    choices, best = select_highlights(
        frames=frames,
        segments=segments,
        duration=120.0,
        target_duration=15.0,
        min_score=30,
        max_clips=2,
    )
    assert len(choices) <= 2
    assert best is not None
    # Выбранные моменты не пересекаются между собой
    ordered = sorted(choices, key=lambda item: item.start)
    for first, second in zip(ordered, ordered[1:]):
        assert first.end <= second.start + 0.01


def test_score_window_quiet_window_scores_low():
    frames = _frames(20.0, 100.0, 100.0)
    result = score_window(
        0.0,
        15.0,
        frames,
        [],
        weights={"emotion": 1.0, "unexpectedness": 1.0, "context": 1.0, "narrative": 1.0, "short_form": 1.0},
    )
    assert 0 <= result.total < 40
    assert result.components["emotion"] < 5
    assert set(result.components) == {"emotion", "unexpectedness", "context", "narrative", "short_form"}


def test_intervals_overlap_math():
    assert intervals_overlap(0, 10, 5, 15) is True
    assert intervals_overlap(0, 10, 10, 20) is False
    assert intervals_overlap(0, 10, 11, 20) is False


def test_generate_metadata_has_variants_hashtags_and_limits():
    generated = generate_metadata(
        category="funny",
        transcript="chat spam funny moment",
        title="Epic Fail",
        streamer_name="demo_streamer",
    )
    assert generated.description
    assert len(generated.alternative_descriptions) >= 1
    assert all(item != generated.description for item in generated.alternative_descriptions)
    assert generated.hashtags
    assert all(not tag.startswith("#") for tag in generated.hashtags)
    assert len(generated.hashtags) <= 10
    assert len(set(generated.hashtags)) == len(generated.hashtags)

    long_description = "Очень длинное описание " * 40
    caption_tiktok = build_caption(long_description, ["funny", "clips"], limit=150)
    caption_instagram = build_caption(long_description, ["funny", "clips"], limit=2200)
    assert len(caption_tiktok) <= 150
    assert len(caption_instagram) <= 2200
    assert "#funny" in caption_tiktok
    assert len(build_caption(long_description, ["funny"], limit=5)) <= 5


def test_normalize_hashtags_strips_splits_and_deduplicates():
    tags = normalize_hashtags("#Funny, funny; #clips  ТЕГ!!! fyp_2026 " + " ".join(f"t{i}" for i in range(20)))
    assert tags[:4] == ["funny", "clips", "тег", "fyp_2026"]
    assert len(tags) <= 10
    assert len(set(tags)) == len(tags)


def _seed_clip(session, username: str = "demo") -> Clip:
    streamer = streamer_service.create_streamer(session, username)
    stream = Stream(streamer_id=streamer.id, source_id="test-stream-1", title="Тестовый стрим", status="analyzed")
    session.add(stream)
    session.flush()
    moment = Moment(
        stream_id=stream.id,
        start_time=1.0,
        end_time=16.0,
        category="funny",
        score=77,
        explanation="Тестовое объяснение",
        transcript="chat funny moment",
        language="en",
    )
    session.add(moment)
    session.flush()
    clip = Clip(moment_id=moment.id, status="ready_for_review", source_start=1.0, source_end=16.0, duration=15.0)
    session.add(clip)
    session.flush()
    session.add(ClipSettings(clip_id=clip.id))
    session.flush()
    return clip


def test_metadata_service_edit_and_platform_limits(ctx):
    with ctx.session() as session:
        clip = _seed_clip(session)
        clip_id = clip.id
        meta = ensure_metadata_for_clip(session, clip_id)
        assert meta is not None
        assert meta.description
        assert meta.hashtags
        assert len(meta.description) <= 2200

        # Повторный вызов без force не перезаписывает ручные правки
        set_description(session, clip_id, "Мой ручной текст описания")
        meta = ensure_metadata_for_clip(session, clip_id)
        assert meta.description == "Мой ручной текст описания"
        assert meta.language == "custom"
        assert len(meta.alternative_descriptions) >= 1

        # Переключение вариантов описания
        first = meta.description
        second = cycle_description(session, clip_id)
        assert second != first
        third = cycle_description(session, clip_id)
        assert third == first or third != second

        set_hashtags(session, clip_id, "#Funny, funny, clips, twitch")
        meta = session.get(ClipMetadata, meta.id)
        assert meta.hashtags == ["funny", "clips", "twitch"]

        clip = session.get(Clip, clip_id)
        tiktok = caption_for_clip(session, clip, "tiktok")
        instagram = caption_for_clip(session, clip, "instagram")
        assert len(tiktok) <= 150
        assert len(instagram) <= 2200
        assert "#funny #clips #twitch" in tiktok

        # Принудительная перегенерация возвращает автоматическое описание
        meta = ensure_metadata_for_clip(session, clip_id, force=True)
        assert meta.language == "en"
        assert "Мой ручной текст" not in (meta.description or "")

        long_text = "Очень длинное описание " * 30
        set_description(session, clip_id, long_text)
        clip = session.get(Clip, clip_id)
        assert len(caption_for_clip(session, clip, "tiktok")) <= 150


def test_metadata_rejects_empty_edits(ctx):
    from app.services.metadata_service import MetadataError

    with ctx.session() as session:
        clip = _seed_clip(session)
        ensure_metadata_for_clip(session, clip.id)
        with pytest.raises(MetadataError):
            set_description(session, clip.id, "   ")
        with pytest.raises(MetadataError):
            set_hashtags(session, clip.id, "# !!!")
        with pytest.raises(MetadataError):
            set_description(session, clip.id, "x" * 2001)
