"""Сборка вертикального видео 1080×1920 (MP4 H.264/AAC) через FFmpeg."""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.analysis.transcript import Segment
from app.rendering.face import detect_face, face_region_for_template
from app.rendering.ffmpeg import MediaToolError, ensure_ffmpeg, run_ffmpeg
from app.rendering.subtitles import render_ass

logger = logging.getLogger(__name__)

OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920
OUTPUT_FPS = 30
BANNER_PLACEMENTS = ("top_left", "top_right", "center", "bottom_left", "bottom_right", "fullscreen")


@dataclass(frozen=True)
class RenderResult:
    output_path: Path
    duration: float
    subtitles_written: bool
    used_layout: str
    face_detected: bool


def _base_filter(
    template: str,
    face_region: tuple[int, int, int, int] | None,
) -> tuple[list[str], str]:
    """Возвращает фрагменты filter_complex и метку готовой основы [base]."""
    filters: list[str] = []
    if template == "auto_face" and face_region is not None:
        x, y, w, h = face_region
        filters.append(
            f"[0:v]fps={OUTPUT_FPS},crop={w}:{h}:{x}:{y},"
            f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={OUTPUT_WIDTH}:{OUTPUT_HEIGHT},setsar=1[base]"
        )
        return filters, "base"

    if template == "facecam_top" and face_region is not None:
        x, y, w, h = face_region
        filters.append(f"[0:v]fps={OUTPUT_FPS},split=2[top_src][bottom_src]")
        filters.append(
            f"[top_src]crop={w}:{h}:{x}:{y},"
            "scale=1080:760:force_original_aspect_ratio=increase,crop=1080:760[top]"
        )
        filters.append(
            "[bottom_src]scale=1080:1160:force_original_aspect_ratio=increase,"
            "crop=1080:1160[bottom]"
        )
        filters.append("[top][bottom]vstack=inputs=2,setsar=1[base]")
        return filters, "base"

    if template == "facecam_overlay" and face_region is not None:
        x, y, w, h = face_region
        filters.append(f"[0:v]fps={OUTPUT_FPS},split=2[main_src][face_src]")
        filters.append(
            "[main_src]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920[main]"
        )
        filters.append(
            f"[face_src]crop={w}:{h}:{x}:{y},"
            "scale=440:440:force_original_aspect_ratio=increase,crop=440:440,"
            "pad=452:452:6:6:white[face]"
        )
        filters.append("[main][face]overlay=40:60,setsar=1[base]")
        return filters, "base"

    # Безопасный вариант по умолчанию (и запасной для шаблонов с лицом):
    # размытый фон на весь экран + исходный кадр по ширине по центру.
    filters.append(f"[0:v]fps={OUTPUT_FPS},split=2[bgsrc][fgsrc]")
    filters.append(
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "gblur=sigma=28,eq=brightness=-0.06:saturation=0.9[bg]"
    )
    filters.append("[fgsrc]scale=1080:-2:force_original_aspect_ratio=decrease[fg]")
    filters.append("[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[base]")
    return filters, "base"


def _banner_filter(
    placement: str,
    banner_type: str,
    duration: float,
    start: float,
    end: float,
) -> tuple[list[str], str, str]:
    """Фильтры баннера: (строки, x, y) и метка [b]; оверлей добавляется отдельно."""
    placement = placement if placement in BANNER_PLACEMENTS else "top_right"
    fmt = "format=rgba,"
    if placement == "fullscreen":
        chain = (
            f"[1:v]fps={OUTPUT_FPS},scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920,{fmt}setpts=PTS-STARTPTS[b]"
        )
        return [chain], "0", "0"
    width = 810 if placement == "center" else 702
    chain = (
        f"[1:v]fps={OUTPUT_FPS},scale={width}:-2:force_original_aspect_ratio=decrease,"
        f"{fmt}setpts=PTS-STARTPTS[b]"
    )
    if placement == "top_left":
        x, y = "48", "150"
    elif placement == "top_right":
        x, y = "W-w-48", "150"
    elif placement == "center":
        x, y = "(W-w)/2", "(H-h)/2"
    elif placement == "bottom_left":
        x, y = "48", "H-h-190"
    else:  # bottom_right
        x, y = "W-w-48", "H-h-190"
    return [chain], x, y


def render_clip(
    *,
    source_path: Path,
    output_path: Path,
    start: float,
    end: float,
    crop_template: str = "blurred_background",
    subtitle_style: str = "classic_white",
    subtitles_enabled: bool = True,
    segments: Sequence[Segment] = (),
    banner_path: Path | None = None,
    banner_type: str | None = None,
    banner_placement: str = "top_right",
    banner_start: float = 0.0,
    banner_duration: float = 3.0,
    ffmpeg_binary: str = "ffmpeg",
    ffmpeg_timeout: int = 1800,
    work_root: Path | None = None,
) -> RenderResult:
    """Рендерит вертикальный MP4 из фрагмента [start, end) исходного видео."""
    ensure_ffmpeg(ffmpeg_binary)
    if not source_path.exists():
        raise MediaToolError("Исходное видео не найдено — возможно, файл был удалён.")
    start = max(0.0, float(start))
    end = float(end)
    duration = end - start
    if duration <= 0.2:
        raise MediaToolError("Слишком короткий фрагмент для сборки видео.")
    if duration > 300:
        raise MediaToolError("Слишком длинный фрагмент: максимум 300 секунд.")

    if work_root is not None:
        work_root.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="render_", dir=str(work_root) if work_root else None))
    final_output = output_path
    thumbnail_path = output_path.with_suffix(".jpg")
    try:
        # Определение лица (если установлен OpenCV) только для шаблонов с лицом
        face = None
        used_layout = crop_template
        face_region: tuple[int, int, int, int] | None = None
        if crop_template in ("auto_face", "facecam_top", "facecam_overlay"):
            face = detect_face(source_path, start, end)
            if face is not None:
                face_region = face_region_for_template(face, crop_template)
            else:
                used_layout = "blurred_background"
        else:
            used_layout = "blurred_background"

        filters, base_label = _base_filter(used_layout, face_region)
        current_label = base_label

        # Субтитры
        subtitles_written = False
        if subtitles_enabled and segments:
            ass_path = workdir / "subs.ass"
            if render_ass(segments, start, end, subtitle_style, ass_path):
                filters.append(f"[{current_label}]ass=subs.ass[vsub]")
                current_label = "vsub"
                subtitles_written = True

        cmd: list[str] = [
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(source_path),
        ]

        # Баннер
        use_banner = bool(
            banner_path
            and banner_path.exists()
            and banner_duration
            and banner_duration > 0
            and banner_start < duration
        )
        if use_banner and banner_path is not None:
            b_type = (banner_type or banner_path.suffix.lstrip(".")).lower()
            b_start = max(0.0, float(banner_start))
            b_end = min(duration, b_start + float(banner_duration))
            if b_end - b_start > 0.05:
                if b_type == "gif":
                    cmd.extend(["-ignore_loop", "0", "-i", str(banner_path)])
                elif b_type == "mp4":
                    cmd.extend(["-stream_loop", "-1", "-i", str(banner_path)])
                else:
                    cmd.extend(["-loop", "1", "-framerate", str(OUTPUT_FPS), "-t", f"{duration:.3f}", "-i", str(banner_path)])
                banner_filters, bx, by = _banner_filter(banner_placement, b_type, duration, b_start, b_end)
                filters.extend(banner_filters)
                filters.append(
                    f"[{current_label}][b]overlay=x={bx}:y={by}:"
                    f"enable='between(t,{b_start:.3f},{b_end:.3f})':format=auto[vbanner]"
                )
                current_label = "vbanner"
            else:
                use_banner = False

        filters.append(f"[{current_label}]null[vout]")
        filter_complex = ";".join(filters)

        temp_output = workdir / "output.mp4"
        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(OUTPUT_FPS),
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-t",
                f"{duration:.3f}",
                "-movflags",
                "+faststart",
                "-map_metadata",
                "-1",
                str(temp_output),
            ]
        )
        run_ffmpeg(
            cmd,
            ffmpeg_binary=ffmpeg_binary,
            timeout=ffmpeg_timeout,
            cwd=workdir,
        )
        if not temp_output.exists() or temp_output.stat().st_size < 1024:
            raise MediaToolError("FFmpeg не создал итоговый файл видео.")

        # Обложка
        thumb_temp = workdir / "thumb.jpg"
        run_ffmpeg(
            [
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{min(1.0, duration / 2.0):.3f}",
                "-i",
                str(temp_output),
                "-frames:v",
                "1",
                "-vf",
                "scale=540:-2",
                str(thumb_temp),
            ],
            ffmpeg_binary=ffmpeg_binary,
            timeout=120,
        )

        final_output.parent.mkdir(parents=True, exist_ok=True)
        # Сначала копируем рядом, затем атомарно заменяем итоговый файл
        staging = final_output.with_name(final_output.name + f".{uuid.uuid4().hex[:8]}.tmp")
        shutil.copyfile(temp_output, staging)
        staging.replace(final_output)
        if thumb_temp.exists():
            thumb_staging = thumbnail_path.with_name(thumbnail_path.name + f".{uuid.uuid4().hex[:8]}.tmp")
            shutil.copyfile(thumb_temp, thumb_staging)
            thumb_staging.replace(thumbnail_path)

        return RenderResult(
            output_path=final_output,
            duration=duration,
            subtitles_written=subtitles_written,
            used_layout=used_layout,
            face_detected=face is not None,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
