"""Тесты реальной сборки вертикального видео через FFmpeg.

Если FFmpeg недоступен (например, в окружении без imageio-ffmpeg), тесты
пропускаются. Для запуска используется локальный бинарник imageio-ffmpeg.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.analysis.transcript import Segment, Word
from app.rendering.ffmpeg import MediaToolError, probe_media, resolve_binary
from app.rendering.renderer import render_clip
from app.rendering.subtitles import build_cues, render_ass

try:  # imageio-ffmpeg нужен только для тестов/локального запуска
    import imageio_ffmpeg

    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:  # noqa: BLE001
    FFMPEG = None

pytestmark = pytest.mark.skipif(not FFMPEG, reason="FFmpeg (imageio-ffmpeg) недоступен")


def _generate_source(path: Path, *, duration: float = 4.0) -> Path:
    cmd = [
        FFMPEG,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=640x360:rate=30",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000",
        "-t",
        f"{duration}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-500:]
    return path


@pytest.fixture(scope="module")
def workdir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("render")


@pytest.fixture(scope="module")
def source_video(workdir: Path) -> Path:
    return _generate_source(workdir / "source.mp4")


@pytest.fixture(scope="module")
def banner_png(workdir: Path) -> Path:
    from PIL import Image, ImageDraw

    path = workdir / "banner.png"
    image = Image.new("RGBA", (400, 120), (255, 0, 0, 200))
    ImageDraw.Draw(image).text((20, 40), "BANNER", fill=(255, 255, 255, 255))
    image.save(path)
    return path


def _segments() -> list[Segment]:
    return [
        Segment(
            0.3,
            1.8,
            "WOW that was crazy!",
            (Word(0.3, 0.8, "WOW"), Word(0.8, 1.2, "that"), Word(1.2, 1.5, "was"), Word(1.5, 1.8, "crazy")),
        ),
        Segment(
            2.0,
            3.6,
            "What a clutch play!",
            (Word(2.0, 2.5, "What"), Word(2.5, 2.8, "a"), Word(2.8, 3.2, "clutch"), Word(3.2, 3.6, "play")),
        ),
    ]


def test_render_clip_produces_vertical_h264_aac_with_subtitles_and_banner(workdir, source_video, banner_png):
    output = workdir / "out_blurred.mp4"
    result = render_clip(
        source_path=source_video,
        output_path=output,
        start=0.0,
        end=4.0,
        crop_template="blurred_background",
        subtitle_style="keywords",
        subtitles_enabled=True,
        segments=_segments(),
        banner_path=banner_png,
        banner_type="png",
        banner_placement="top_right",
        banner_start=0.5,
        banner_duration=2.0,
        ffmpeg_binary=FFMPEG,
        ffmpeg_timeout=300,
        work_root=workdir / "tmp",
    )
    assert output.is_file() and output.stat().st_size > 10_000
    assert output.with_suffix(".jpg").is_file(), "обложка должна быть создана рядом с видео"
    assert result.duration == pytest.approx(4.0)
    assert result.subtitles_written is True
    assert result.used_layout == "blurred_background"
    assert result.face_detected is False

    info = probe_media(output, ffmpeg_binary=FFMPEG, ffprobe_binary="ffprobe-not-installed")
    assert info.has_video is True
    assert info.has_audio is True
    assert info.width == 1080
    assert info.height == 1920
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert info.duration == pytest.approx(4.0, abs=0.3)


def test_render_clip_facecam_template_falls_back_without_face_detection(workdir, source_video):
    output = workdir / "out_facecam.mp4"
    result = render_clip(
        source_path=source_video,
        output_path=output,
        start=0.0,
        end=3.0,
        crop_template="facecam_top",
        subtitles_enabled=False,
        segments=(),
        ffmpeg_binary=FFMPEG,
        ffmpeg_timeout=300,
        work_root=workdir / "tmp",
    )
    assert output.is_file() and output.stat().st_size > 10_000
    assert result.subtitles_written is False
    # Без OpenCV/обнаруженного лица используется размытый фон
    assert result.used_layout == "blurred_background"
    info = probe_media(output, ffmpeg_binary=FFMPEG, ffprobe_binary="ffprobe-not-installed")
    assert (info.width, info.height) == (1080, 1920)
    assert info.duration == pytest.approx(3.0, abs=0.3)


def test_render_clip_validates_inputs(workdir, source_video):
    with pytest.raises(MediaToolError):
        render_clip(
            source_path=workdir / "missing.mp4",
            output_path=workdir / "x.mp4",
            start=0.0,
            end=2.0,
            ffmpeg_binary=FFMPEG,
        )
    with pytest.raises(MediaToolError):
        render_clip(
            source_path=source_video,
            output_path=workdir / "y.mp4",
            start=1.0,
            end=1.1,
            ffmpeg_binary=FFMPEG,
        )
    with pytest.raises(MediaToolError):
        render_clip(
            source_path=source_video,
            output_path=workdir / "z.mp4",
            start=0.0,
            end=2.0,
            ffmpeg_binary=str(workdir / "no-such-ffmpeg-binary"),
        )
    assert resolve_binary(str(workdir / "no-such-ffmpeg"), label="FFmpeg") is None
    assert resolve_binary(FFMPEG, label="FFmpeg") == FFMPEG


def test_subtitles_ass_contains_cues_and_styles(tmp_path):
    segments = _segments()
    cues = build_cues(segments, 0.0, 4.0, "classic_white")
    assert cues, "должны получиться хотя бы одни субтитры"
    assert all(0.0 <= cue.start < cue.end <= 4.0 + 0.01 for cue in cues)
    for style in ("classic_white", "outlined", "keywords", "dynamic"):
        ass_path = tmp_path / f"{style}.ass"
        assert render_ass(segments, 0.0, 4.0, style, ass_path) is True
        content = ass_path.read_text(encoding="utf-8")
        assert "[Script Info]" in content
        assert "Dialogue:" in content
        assert "PlayResX: 1080" in content and "PlayResY: 1920" in content

    # Нет пересечения с фрагментом — субтитры не создаются
    empty_path = tmp_path / "empty.ass"
    assert render_ass([Segment(10.0, 12.0, "Поздно")], 0.0, 4.0, "classic_white", empty_path) is False
