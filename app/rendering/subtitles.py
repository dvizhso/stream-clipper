"""Генерация субтитров в формате ASS (libass) с разными стилями."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.analysis.transcript import Segment, Word

HIGHLIGHT_WORDS: tuple[str, ...] = (
    "omg", "wow", "crazy", "insane", "haha", "lol", "lmao", "what", "wtf", "wait", "no way",
    "never", "best", "worst", "win", "won", "lost", "fail", "clutch", "boss", "victory", "epic",
    "боже", "вау", "ого", "безум", "смешн", "ахах", "хаха", "черт", "блин", "победа", "проиграл",
    "клатч", "лучший", "худший", "невероятно", "шок", "фейл", "эпик", "что", "да ладно",
    "krass", "wahnsinn", "verrückt", "unglaublich", "sieg", "verloren", "witzig", "was",
)

_STYLE_SETTINGS: dict[str, dict[str, str]] = {
    "classic_white": {"font_size": "72", "outline": "2", "shadow": "0", "bold": "-1", "margin_v": "220"},
    "outlined": {"font_size": "74", "outline": "7", "shadow": "2", "bold": "-1", "margin_v": "220"},
    "keywords": {"font_size": "74", "outline": "4", "shadow": "1", "bold": "-1", "margin_v": "220"},
    "dynamic": {"font_size": "90", "outline": "5", "shadow": "2", "bold": "-1", "margin_v": "260"},
}

_WORD_RE = re.compile(r"[0-9a-zA-Zа-яА-ЯёЁäöüÄÖÜß]+")
_ASS_DEFAULT_STYLE = (
    "Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H99000000,"
    "{bold},0,0,0,100,100,0,0,1,{outline},{shadow},2,70,70,{margin_v},1"
)


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


def _ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(total_cs, 360000)
    minutes, remainder = divmod(remainder, 6000)
    secs, centis = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _escape_text(text: str) -> str:
    cleaned = " ".join((text or "").replace("\n", " ").split())
    cleaned = cleaned.replace("\\", "/").replace("{", "(").replace("}", ")")
    return cleaned


def _clamp_cue(start: float, end: float, duration: float, minimum: float = 0.35) -> tuple[float, float] | None:
    start = min(max(0.0, start), duration)
    end = min(max(start + minimum, end), duration)
    if start >= duration - 0.05 or end <= start:
        return None
    return start, end


def _words_to_chunks(
    words: list[Word],
    clip_start: float,
    duration: float,
    *,
    style: str,
) -> list[SubtitleCue]:
    cues: list[SubtitleCue] = []
    local_words: list[tuple[float, float, str]] = []
    for word in words:
        if word.end <= clip_start or word.start >= clip_start + duration:
            continue
        start = max(0.0, word.start - clip_start)
        end = min(duration, word.end - clip_start)
        text = _escape_text(word.text)
        if text and end > start:
            local_words.append((start, end, text))

    if style == "dynamic":
        max_chars, max_words, max_duration = 20, 2, 1.6
    else:
        max_chars, max_words, max_duration = 38, 7, 3.6

    current: list[tuple[float, float, str]] = []

    def flush() -> None:
        nonlocal current
        if not current:
            return
        start = current[0][0]
        end = max(current[-1][1] + 0.12, start + 0.45)
        clamped = _clamp_cue(start, end, duration)
        if clamped:
            text = " ".join(item[2] for item in current)
            cues.append(SubtitleCue(start=clamped[0], end=clamped[1], text=text))
        current = []

    for item in local_words:
        if current:
            gap = item[0] - current[-1][1]
            candidate_text = " ".join([entry[2] for entry in current] + [item[2]])
            would_exceed = (
                len(candidate_text) > max_chars
                or len(current) >= max_words
                or gap > 0.7
                or (item[1] - current[0][0]) > max_duration
            )
            if would_exceed:
                flush()
        current.append(item)
    flush()
    return cues


def _segments_to_chunks(
    segments: list[Segment],
    clip_start: float,
    duration: float,
    *,
    style: str,
) -> list[SubtitleCue]:
    cues: list[SubtitleCue] = []
    max_chars_per_line = 22 if style == "dynamic" else 38
    for segment in segments:
        if segment.end <= clip_start or segment.start >= clip_start + duration:
            continue
        seg_start = max(clip_start, segment.start)
        seg_end = min(clip_start + duration, segment.end)
        if seg_end <= seg_start:
            continue
        words = _escape_text(segment.text).split()
        if not words:
            continue
        chunks: list[list[str]] = []
        current: list[str] = []
        for word in words:
            if current and len(" ".join(current + [word])) > max_chars_per_line:
                chunks.append(current)
                current = [word]
            else:
                current.append(word)
        if current:
            chunks.append(current)

        total_chars = max(1, sum(len(" ".join(chunk)) for chunk in chunks))
        cursor = seg_start
        total_time = seg_end - seg_start
        for chunk in chunks:
            text = " ".join(chunk)
            share = total_time * len(text) / total_chars
            clamped = _clamp_cue(cursor - clip_start, cursor - clip_start + max(0.5, share), duration)
            if clamped:
                cues.append(SubtitleCue(start=clamped[0], end=clamped[1], text=text))
            cursor += share
    return cues


def _keyword_format(text: str, style: str, dynamic: bool) -> str:
    words = text.split()
    rendered: list[str] = []
    for index, word in enumerate(words):
        lowered = "".join(_WORD_RE.findall(word)).lower()
        highlighted = style == "keywords" and any(lowered.startswith(stem) for stem in HIGHLIGHT_WORDS)
        if dynamic and index == 0:
            highlighted = True
        if highlighted:
            rendered.append(r"{\c&H0000FFFF&}" + word + r"{\c&H00FFFFFF&}")
        else:
            rendered.append(word)
    return " ".join(rendered)


def build_cues(
    segments: Sequence[Segment],
    clip_start: float,
    clip_end: float,
    style: str,
) -> list[SubtitleCue]:
    """Готовит реплики субтитров относительно начала нарезанного фрагмента."""
    duration = max(0.5, clip_end - clip_start)
    style = style if style in _STYLE_SETTINGS else "classic_white"
    words: list[Word] = []
    for segment in segments:
        if segment.words:
            words.extend(segment.words)
    if words:
        cues = _words_to_chunks(words, clip_start, duration, style=style)
    else:
        usable = [segment for segment in segments if segment.text.strip()]
        cues = _segments_to_chunks(usable, clip_start, duration, style=style)

    # Убираем наложения: следующий субтитр начинается не раньше предыдущего (с небольшим зазором)
    result: list[SubtitleCue] = []
    for cue in cues:
        start, end = cue.start, cue.end
        if result and start < result[-1].end:
            start = result[-1].end + 0.02
            if start >= end - 0.1:
                continue
        if start >= duration - 0.05:
            continue
        result.append(SubtitleCue(start=start, end=min(end, duration), text=cue.text))
    return result


def render_ass(
    segments: Sequence[Segment],
    clip_start: float,
    clip_end: float,
    style: str,
    output_path: Path,
) -> bool:
    """Записывает ASS-файл. Возвращает False, если субтитров нет."""
    cues = build_cues(segments, clip_start, clip_end, style)
    if not cues:
        return False

    style_key = style if style in _STYLE_SETTINGS else "classic_white"
    params = _STYLE_SETTINGS[style_key]
    if style_key == "dynamic":
        primary = "&H00FFFFFF"
        params = {**params, "bold": "-1"}
    elif style_key == "classic_white":
        primary = "&H00FFFFFF"
    elif style_key == "keywords":
        primary = "&H00FFFFFF"
    else:
        primary = "&H00FFFFFF"

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        _ASS_DEFAULT_STYLE.format(
            font="Arial",
            size=params["font_size"],
            bold=params["bold"],
            outline=params["outline"],
            shadow=params["shadow"],
            margin_v=params["margin_v"],
        ).replace("&H00FFFFFF", primary, 1),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    dynamic = style_key == "dynamic"
    lines: list[str] = []
    for cue in cues:
        text = _keyword_format(cue.text, style_key, dynamic)
        prefix = r"{\fad(70,70)\fscx78\fscy78\t(0,120,\fscx100\fscy100)}" if dynamic else r"{\fad(90,90)}"
        lines.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,{prefix}{text}"
        )

    output_path.write_text("\n".join(header + lines) + "\n", encoding="utf-8")
    return True
