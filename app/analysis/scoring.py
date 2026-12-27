"""Оценка интересных моментов от 0 до 100 по пяти сигналам.

Каждый сигнал даёт от 0 до 20 баллов:
  • эмоции (громкость, разброс, эмоциональные слова);
  • неожиданность (резкий скачок громкости, удивлённые фразы);
  • контекст (тематические слова, речь, активность);
  • сюжет (структура речи, динамика, длительность);
  • формат (захват внимания в начале, отсутствие «провалов», длина).

Итог — взвешенная сумма, ограниченная 0–100. Веса задаются в .env.
Оценка эвристическая (работает локально и бесплатно), а не «понимание» видео
языковой моделью; объяснение показывает, какие признаки её сформировали.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.analysis.audio import AudioFrame
from app.analysis.transcript import Segment, segments_text

DEFAULT_WEIGHTS: dict[str, float] = {
    "emotion": 1.0,
    "unexpectedness": 1.0,
    "context": 1.0,
    "narrative": 1.0,
    "short_form": 1.0,
}

SIGNAL_LABELS_RU: dict[str, str] = {
    "emotion": "Эмоции",
    "unexpectedness": "Неожиданность",
    "context": "Контекст",
    "narrative": "Сюжет",
    "short_form": "Формат",
}

CATEGORY_RU: dict[str, str] = {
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

_EMOTION_CUES: tuple[str, ...] = (
    "omg",
    "wow",
    "oh my god",
    "crazy",
    "insane",
    "haha",
    "hahaha",
    "lol",
    "lmao",
    "funny",
    "damn",
    "боже",
    "вау",
    "ого",
    "ничего себе",
    "безум",
    "смешн",
    "ахах",
    "хаха",
    "пиздец",
    "черт",
    "блин",
    "krass",
    "wahnsinn",
    "verrückt",
    "witzig",
    "lachen",
)

_UNEXPECTED_CUES: tuple[str, ...] = (
    "what",
    "wtf",
    "wait",
    "no way",
    "unbelievable",
    "can't believe",
    "are you serious",
    "come on",
    "не может быть",
    "да ладно",
    "серьезно",
    "серьёзно",
    "что",
    "да ну",
    "ничего себе",
    "как так",
    "unglaublich",
    "unfassbar",
    "warte",
    "was",
    "oder",
)

_CONTEXT_CUES: tuple[str, ...] = (
    "game",
    "игра",
    "стрим",
    "stream",
    "twitch",
    "chat",
    "чат",
    "клатч",
    "clutch",
    "босс",
    "boss",
    "лобби",
    "lobby",
    "rank",
    "ранг",
    "турнир",
    "матч",
    "match",
    "победа",
    "поражение",
    "gg",
    "эйс",
    "ace",
    "headshot",
    "хедшот",
    "ульта",
    "ultimate",
    "spiel",
    "sieg",
    "niederlage",
    "match",
    "team",
)

_CATEGORY_CUES: dict[str, tuple[str, ...]] = {
    "funny": ("смешн", "ахах", "хаха", "ржа", "lol", "lmao", "haha", "funny", "witzig", "lachen", "мем", "meme"),
    "unexpected": ("не может быть", "да ладно", "что", "wtf", "wait", "no way", "unbelievable", "unglaublich", "unfassbar", "внезапно"),
    "emotional": ("боже", "омг", "omg", "wow", "вау", "безум", "crazy", "insane", "krass", "wahnsinn", "черт", "блин", "реакция", "reaction"),
    "gameplay": ("клатч", "clutch", "эйс", "ace", "хедшот", "headshot", "ульта", "ultimate", "комбо", "combo", "gameplay", "геймплей", "босс", "boss", "penta", "quadra", "тройной"),
    "argument": ("спор", "докажи", "не согласен", "ты не прав", "argument", "streit", "disagree", "wrong"),
    "victory": ("победа", "выиграл", "win", "победили", "gg", "sieg", "gewonnen", "victory", "чемпион"),
    "defeat": ("поражение", "проиграл", "lose", "lost", "defeat", "niederlage", "verloren", "фейл", "fail"),
    "statement": ("запомни", "секрет", "признаюсь", "расскажу", "на самом деле", "statement", "secret", "eigentlich"),
    "answer": ("ответ", "отвечай", "вопрос", "answer", "frage", "antwort", "почему", "зачем"),
    "reaction": ("реакция", "reaction", "reagiert", "смотри", "look", "глянь", "shock"),
    "chat": ("чат", "chat", "зрители", "viewer", "подписчик", "stream chat", "twitch chat"),
}

_MIN_CLIP_SECONDS = 3.0
_TOKEN_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁäöüÄÖÜß0-9]+")


@dataclass(frozen=True)
class HighlightChoice:
    """Оценённый фрагмент — кандидат на нарезку."""

    start: float
    end: float
    total: int
    components: dict[str, float]
    category: str
    explanation: str
    transcript: str
    language: str | None
    signals: dict[str, Any]

    @property
    def duration(self) -> float:
        return self.end - self.start


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _tokenize(text: str) -> list[str]:
    return [match.group(0).lower() for match in _TOKEN_RE.finditer(text or "")]


def count_cues(text: str, cues: Sequence[str]) -> int:
    """Сколько различных слов-подсказок встречается в тексте."""
    if not text:
        return 0
    normalized = " " + " ".join(_tokenize(text)) + " "
    tokens = normalized.split()
    hits = 0
    for cue in cues:
        cue_l = cue.lower()
        if " " in cue_l:
            if f" {cue_l} " in normalized or cue_l in text.lower():
                # для фраз с дефисом/апострофом дополнительно проверяем подстроку
                if cue_l in text.lower() or f" {cue_l} " in normalized:
                    hits += 1
        elif any(token.startswith(cue_l) for token in tokens):
            hits += 1
    return hits


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _frames_in_range(frames: Sequence[AudioFrame], start: float, end: float) -> list[float]:
    return [frame.rms_db for frame in frames if start <= frame.time < end]


def _best_category(text: str) -> tuple[str, int]:
    best_category = "other"
    best_hits = 0
    for category, cues in _CATEGORY_CUES.items():
        hits = count_cues(text, cues)
        if hits > best_hits:
            best_category, best_hits = category, hits
    return best_category, best_hits


def score_window(
    start: float,
    end: float,
    frames: Sequence[AudioFrame],
    segments: Sequence[Segment],
    *,
    title: str = "",
    weights: Mapping[str, float] | None = None,
    language: str | None = None,
) -> HighlightChoice:
    """Оценивает один интервал [start, end) исходного видео."""
    start = max(0.0, float(start))
    end = max(start + 0.01, float(end))
    duration = end - start

    window_db = _frames_in_range(frames, start, end)
    all_db = sorted(frame.rms_db for frame in frames) if frames else []
    baseline = _quantile(all_db, 0.5) if all_db else None

    if window_db:
        sorted_window = sorted(window_db)
        peak = max(window_db)
        mean = statistics.fmean(window_db)
        std = statistics.pstdev(window_db) if len(window_db) > 1 else 0.0
        p90 = _quantile(sorted_window, 0.9)
        p10 = _quantile(sorted_window, 0.1)
        contrast = max(0.0, p90 - p10)
        max_jump = max(0.0, max((b - a for a, b in zip(window_db, window_db[1:])), default=0.0))
        baseline_value = baseline if baseline is not None else mean
        prominence = max(0.0, peak - baseline_value)
        energy_ratio = sum(1 for value in window_db if value > baseline_value + 6.0) / len(window_db)
        hook_end = start + min(2.5, max(0.5, duration / 3))
        hook_db = _frames_in_range(frames, start, hook_end)
        hook_prominence = max(0.0, max(hook_db) - baseline_value) if hook_db else 0.0
        quiet_tail = _frames_in_range(frames, max(start, end - 1.5), end)
        tail_ratio = (
            sum(1 for value in quiet_tail if value < baseline_value - 10.0) / len(quiet_tail)
            if quiet_tail
            else 1.0
        )
    else:
        peak = mean = std = contrast = max_jump = prominence = energy_ratio = hook_prominence = 0.0
        baseline_value = baseline or -90.0
        tail_ratio = 1.0

    transcript = segments_text(list(segments), start, end)
    tokens = _tokenize(transcript)
    word_count = len(tokens)
    speech_seconds = sum(
        max(0.0, min(end, seg.end) - max(start, seg.start))
        for seg in segments
        if seg.end > start and seg.start < end and seg.text.strip()
    )
    speech_seconds = min(duration, speech_seconds)
    speech_rate = word_count / max(1.0, speech_seconds) if word_count else 0.0
    has_speech = word_count > 0
    exclamations = transcript.count("!") + transcript.count("‼")
    questions = transcript.count("?")
    title_tokens = _tokenize(title)
    title_hits = count_cues(title, _CONTEXT_CUES)

    emotion_cues = count_cues(transcript, _EMOTION_CUES)
    unexpected_cues = count_cues(transcript, _UNEXPECTED_CUES)
    context_cues = count_cues(transcript, _CONTEXT_CUES)
    category, category_hits = _best_category(transcript)
    if category == "other":
        if unexpected_cues or max_jump >= 10.0:
            category = "unexpected"
        elif emotion_cues or prominence >= 8.0:
            category = "emotional"
        elif context_cues or title_hits:
            category = "gameplay"
        elif has_speech:
            category = "statement"
        else:
            category = "reaction" if prominence >= 4.0 else "other"

    # --- Пять сигналов, каждый 0–20 -------------------------------------
    emotion = 20.0 * _clamp(
        0.45 * _clamp(prominence / 14.0)
        + 0.25 * _clamp(std / 7.0)
        + 0.20 * _clamp(emotion_cues / 2.0)
        + 0.10 * _clamp((exclamations + questions) / 2.0)
    )

    unexpectedness = 20.0 * _clamp(
        0.50 * _clamp(max_jump / 12.0)
        + 0.25 * _clamp(contrast / 15.0)
        + 0.25 * _clamp(unexpected_cues / 2.0)
    )

    speech_activity = _clamp(speech_rate / 2.6) if has_speech else 0.0
    energy_activity = _clamp((energy_ratio + hook_prominence / 20.0) / 1.5)
    activity = speech_activity if has_speech else energy_activity
    context = 20.0 * _clamp(
        0.35 * _clamp(context_cues / 3.0)
        + 0.20 * _clamp((category_hits + title_hits) / 2.0)
        + 0.30 * activity
        + 0.15 * _clamp(speech_seconds / max(1.0, duration))
    )

    arc = _clamp(0.55 * _clamp(std / 7.0) + 0.45 * _clamp(contrast / 15.0))
    speech_structure = (
        _clamp(0.6 * _clamp(speech_seconds / max(1.0, duration)) + 0.4 * _clamp(speech_rate / 2.6))
        if has_speech
        else 0.0
    )
    length_fit = 1.0 if 15.0 <= duration <= 90.0 else (0.85 if duration >= 8.0 else _clamp(duration / 8.0))
    narrative = 20.0 * _clamp(
        0.30 * arc + 0.30 * speech_structure + 0.25 * length_fit + 0.15 * (1.0 - 0.5 * tail_ratio)
    )

    hook_cues = count_cues(
        segments_text(list(segments), start, min(end, start + 5.0)),
        _EMOTION_CUES + _UNEXPECTED_CUES,
    )
    hook = _clamp(
        0.55 * _clamp(hook_prominence / 12.0)
        + 0.25 * _clamp(hook_cues / 1.0)
        + 0.20 * (_clamp(energy_ratio / 0.3) if not has_speech else _clamp(speech_rate / 2.8))
    )
    clean = 1.0 - 0.5 * _clamp(tail_ratio)
    short_form = 20.0 * _clamp(0.45 * hook + 0.35 * length_fit + 0.20 * clean)

    components = {
        "emotion": round(_clamp(emotion, 0.0, 20.0), 1),
        "unexpectedness": round(_clamp(unexpectedness, 0.0, 20.0), 1),
        "context": round(_clamp(context, 0.0, 20.0), 1),
        "narrative": round(_clamp(narrative, 0.0, 20.0), 1),
        "short_form": round(_clamp(short_form, 0.0, 20.0), 1),
    }

    effective_weights = {key: float((weights or DEFAULT_WEIGHTS).get(key, 1.0)) for key in DEFAULT_WEIGHTS}
    weighted_total = sum(components[key] * effective_weights[key] for key in DEFAULT_WEIGHTS)
    total = int(round(max(0.0, min(100.0, weighted_total))))

    signals: dict[str, Any] = {
        "duration": round(duration, 2),
        "baseline_db": round(baseline_value, 1),
        "peak_db": round(peak, 1),
        "mean_db": round(mean, 1),
        "prominence_db": round(prominence, 1),
        "contrast_db": round(contrast, 1),
        "max_jump_db": round(max_jump, 1),
        "energy_ratio": round(energy_ratio, 3),
        "hook_prominence_db": round(hook_prominence, 1),
        "silence_tail_ratio": round(tail_ratio, 3),
        "word_count": word_count,
        "speech_seconds": round(speech_seconds, 2),
        "speech_rate_wps": round(speech_rate, 2),
        "emotion_cues": emotion_cues,
        "unexpected_cues": unexpected_cues,
        "context_cues": context_cues,
        "category_cues": category_hits,
        "title_cues": title_hits,
        "has_audio_analysis": bool(window_db),
        "has_speech": has_speech,
    }

    explanation = _build_explanation(
        total=total,
        components=components,
        category=category,
        signals=signals,
        transcript=transcript,
        weights=effective_weights,
    )

    return HighlightChoice(
        start=round(start, 2),
        end=round(end, 2),
        total=total,
        components=components,
        category=category,
        explanation=explanation,
        transcript=transcript,
        language=language,
        signals=signals,
    )


def _build_explanation(
    *,
    total: int,
    components: Mapping[str, float],
    category: str,
    signals: Mapping[str, Any],
    transcript: str,
    weights: Mapping[str, float],
) -> str:
    category_ru = CATEGORY_RU.get(category, category)
    lines = [f"Оценка {total}/100. Категория: {category_ru}."]

    audio_note = (
        f"громкость выше обычного фона на {signals['prominence_db']} дБ, "
        f"разброс громкости {signals['contrast_db']} дБ, резкий скачок {signals['max_jump_db']} дБ"
        if signals["has_audio_analysis"]
        else "звуковая дорожка отсутствует или не проанализирована"
    )
    lines.append(f"• Эмоции — {components['emotion']}/20: {audio_note}.")
    lines.append(
        f"• Неожиданность — {components['unexpectedness']}/20: резкая смена громкости "
        f"и {signals['unexpected_cues']} удивлённых/неожиданных слов в речи."
    )
    speech_note = (
        f"в окне {signals['word_count']} слов, темп речи {signals['speech_rate_wps']} слов/с"
        if signals["has_speech"]
        else "распознанной речи нет — контекст оценён по звуковой активности"
    )
    lines.append(
        f"• Контекст — {components['context']}/20: тематических слов — "
        f"{signals['context_cues']}, {speech_note}."
    )
    lines.append(
        f"• Сюжет — {components['narrative']}/20: длительность {signals['duration']} с, "
        f"динамика громкости и структура речи учтены."
    )
    lines.append(
        f"• Формат — {components['short_form']}/20: громкость в первые секунды выше фона на "
        f"{signals['hook_prominence_db']} дБ; хвост с тишиной — "
        f"{'да' if signals['silence_tail_ratio'] > 0.5 else 'нет'}."
    )
    if any(abs(value - 1.0) > 1e-6 for value in weights.values()):
        lines.append(
            "Веса сигналов: "
            + ", ".join(f"{key}={weights[key]:g}" for key in DEFAULT_WEIGHTS)
            + "."
        )
    if transcript:
        short = " ".join(transcript.split())
        if len(short) > 180:
            short = short[:179].rstrip() + "…"
        lines.append(f"Фрагмент речи: «{short}»")
    return "\n".join(lines)


def build_windows(duration: float, target_duration: float) -> list[tuple[float, float]]:
    """Скользящие окна длиной target_duration (не длиннее самого видео)."""
    if duration < _MIN_CLIP_SECONDS:
        return []
    target = min(float(target_duration), float(duration))
    if duration <= target + 2.0:
        return [(0.0, round(float(duration), 2))]

    step = max(4.0, target / 5.0)
    max_windows = 1800
    if (duration - target) / step > max_windows:
        step = (duration - target) / max_windows

    starts: list[float] = []
    current = 0.0
    while current + target <= duration + 0.05:
        starts.append(current)
        current += step
    last_start = max(0.0, duration - target)
    if not starts or last_start - starts[-1] > 0.5:
        starts.append(last_start)

    windows: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    for raw_start in starts:
        start = round(min(max(0.0, raw_start), duration - target), 1)
        end = round(min(duration, start + target), 1)
        if end - start < _MIN_CLIP_SECONDS:
            continue
        key = (start, end)
        if key not in seen:
            seen.add(key)
            windows.append(key)
    return windows


def intervals_overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> bool:
    return a_start < b_end and b_start < a_end


def select_highlights(
    *,
    frames: Sequence[AudioFrame],
    segments: Sequence[Segment],
    duration: float,
    target_duration: float,
    min_score: int,
    max_clips: int,
    excluded_intervals: Sequence[tuple[float, float]] = (),
    weights: Mapping[str, float] | None = None,
    title: str = "",
    language: str | None = None,
    min_window_seconds: float = _MIN_CLIP_SECONDS,
) -> tuple[list[HighlightChoice], int | None]:
    """Оценивает окна и выбирает до max_clips непересекающихся моментов.

    Возвращает (выбранные моменты по времени, лучшая оценка среди окон).
    """
    windows = build_windows(duration, target_duration)
    scored: list[HighlightChoice] = []
    for start, end in windows:
        if end - start < min_window_seconds:
            continue
        if any(intervals_overlap(start, end, ex_start, ex_end) for ex_start, ex_end in excluded_intervals):
            continue
        scored.append(
            score_window(
                start,
                end,
                frames,
                segments,
                title=title,
                weights=weights,
                language=language,
            )
        )

    if not scored:
        return [], None

    best_score = max(item.total for item in scored)
    eligible = [item for item in scored if item.total >= min_score]
    eligible.sort(key=lambda item: (-item.total, -item.duration, item.start))

    selected: list[HighlightChoice] = []
    for candidate in eligible:
        if len(selected) >= max_clips:
            break
        if any(
            intervals_overlap(candidate.start, candidate.end, chosen.start, chosen.end)
            for chosen in selected
        ):
            continue
        selected.append(candidate)

    selected.sort(key=lambda item: item.start)
    return selected, best_score
