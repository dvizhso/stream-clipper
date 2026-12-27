"""Локальная генерация описаний и хэштегов (English/Deutsch) без платных API.

Тексты строятся по шаблонам для категории момента и ключевым словам из
заголовка/транскрипта. Это не языковая модель: владелец всегда может
отредактировать описание и хэштеги в Telegram перед публикацией.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "you", "your", "are", "was", "were", "have",
    "from", "not", "but", "what", "when", "how", "why", "who", "will", "just", "like", "they",
    "them", "there", "here", "about", "into", "over", "under", "very", "really", "then", "than",
    "ich", "und", "der", "die", "das", "nicht", "mit", "auf", "für", "ein", "eine", "einen",
    "это", "как", "что", "чтобы", "его", "она", "они", "так", "вот", "уже", "или", "было",
    "stream", "twitch", "clip", "clips", "gameplay", "video", "live", "стрим", "игра",
}

CATEGORY_HASHTAGS: dict[str, tuple[str, ...]] = {
    "funny": ("funny", "funnyclips", "lol"),
    "unexpected": ("unexpected", "waitforit", "omg"),
    "emotional": ("reaction", "emotional", "omg"),
    "gameplay": ("gameplay", "gaming", "clips"),
    "argument": ("argument", "discussion", "debate"),
    "victory": ("victory", "win", "clutch"),
    "defeat": ("defeat", "fail", "epicfail"),
    "statement": ("storytime", "truth", "stream"),
    "answer": ("answer", "qna", "stream"),
    "reaction": ("reaction", "shorts", "viral"),
    "chat": ("twitchchat", "chat", "reaction"),
    "other": ("stream", "highlights", "clips"),
}

_TEMPLATES: dict[str, dict[str, tuple[str, str, str]]] = {
    "funny": {
        "en": (
            "😂 {hook} — I can't stop laughing at this moment!",
            "😂 {hook} — this funny moment made my whole stream!",
            "😹 Wait for it… {hook}. Pure comedy!",
        ),
        "de": (
            "😂 {hook} — ich kann über diesen Moment einfach nicht aufhören zu lachen!",
            "😂 {hook} — dieser lustige Moment hat meinen ganzen Stream gerettet!",
            "😹 Warte bis zum Ende… {hook}. Einfach zum Lachen!",
        ),
    },
    "unexpected": {
        "en": (
            "😱 {hook} — nobody expected this plot twist!",
            "🤯 {hook} — wait for the unexpected ending!",
            "😳 {hook} — I did NOT see that coming!",
        ),
        "de": (
            "😱 {hook} — mit dieser Wendung hat niemand gerechnet!",
            "🤯 {hook} — warte auf das unerwartete Ende!",
            "😳 {hook} — damit habe ich wirklich nicht gerechnet!",
        ),
    },
    "emotional": {
        "en": (
            "🔥 {hook} — the reaction says it all!",
            "😤 {hook} — you can feel the emotion in this moment!",
            "💥 {hook} — full reaction, zero filter.",
        ),
        "de": (
            "🔥 {hook} — die Reaktion sagt einfach alles!",
            "😤 {hook} — diesen Moment muss man einfach fühlen!",
            "💥 {hook} — volle Reaktion, ohne Filter.",
        ),
    },
    "gameplay": {
        "en": (
            "🎮 {hook} — clean gameplay and a smart play!",
            "🕹 {hook} — watch this move come together!",
            "⚡ {hook} — that's how you make a big play.",
        ),
        "de": (
            "🎮 {hook} — sauberes Gameplay und ein kluger Spielzug!",
            "🕹 {hook} — schau dir diesen Spielzug an!",
            "⚡ {hook} — so macht man einen starken Spielzug.",
        ),
    },
    "argument": {
        "en": (
            "👀 {hook} — things got a little heated!",
            "🗣 {hook} — agree or disagree?",
            "🔥 {hook} — that debate went off the rails.",
        ),
        "de": (
            "👀 {hook} — da wurde es etwas hitzig!",
            "🗣 {hook} — stimmst du zu oder nicht?",
            "🔥 {hook} — diese Diskussion ist eskaliert.",
        ),
    },
    "victory": {
        "en": (
            "🏆 {hook} — what a win!",
            "🎉 {hook} — the celebration says it all!",
            "💪 {hook} — well deserved victory!",
        ),
        "de": (
            "🏆 {hook} — was für ein Sieg!",
            "🎉 {hook} — die Feier sagt einfach alles!",
            "💪 {hook} — ein verdienter Sieg!",
        ),
    },
    "defeat": {
        "en": (
            "💀 {hook} — that did not go as planned…",
            "😅 {hook} — we've all been there!",
            "🫠 {hook} — an epic fail in real time.",
        ),
        "de": (
            "💀 {hook} — das lief anders als geplant…",
            "😅 {hook} — das kennen wir alle!",
            "🫠 {hook} — ein epischer Fail in Echtzeit.",
        ),
    },
    "statement": {
        "en": (
            "💬 {hook} — this is worth hearing.",
            "🎙 {hook} — an honest moment from the stream.",
            "🧠 {hook} — simple words, big point.",
        ),
        "de": (
            "💬 {hook} — das solltest du gehört haben.",
            "🎙 {hook} — ein ehrlicher Moment aus dem Stream.",
            "🧠 {hook} — einfache Worte, große Wirkung.",
        ),
    },
    "answer": {
        "en": (
            "🎤 {hook} — the answer we didn't expect!",
            "❓ {hook} — the question was simple, the answer was not.",
            "💡 {hook} — quick question, honest answer.",
        ),
        "de": (
            "🎤 {hook} — die Antwort, mit der niemand gerechnet hat!",
            "❓ {hook} — die Frage war einfach, die Antwort nicht.",
            "💡 {hook} — kurze Frage, ehrliche Antwort.",
        ),
    },
    "reaction": {
        "en": (
            "👀 {hook} — the reaction says everything!",
            "🤯 {hook} — instant reaction, no cuts!",
            "😲 {hook} — watch the face at the end!",
        ),
        "de": (
            "👀 {hook} — die Reaktion sagt alles!",
            "🤯 {hook} — sofortige Reaktion, ohne Schnitt!",
            "😲 {hook} — schau dir das Gesicht am Ende an!",
        ),
    },
    "chat": {
        "en": (
            "💬 {hook} — the chat went wild!",
            "📣 {hook} — the stream chat called it!",
            "👀 {hook} — chat was right about this one.",
        ),
        "de": (
            "💬 {hook} — der Chat ist völlig ausgeflippt!",
            "📣 {hook} — der Stream-Chat hat es kommen sehen!",
            "👀 {hook} — der Chat hatte recht.",
        ),
    },
    "other": {
        "en": (
            "🎬 {hook} — a moment worth rewatching.",
            "✨ {hook} — highlights from the stream.",
            "👀 {hook} — watch till the end.",
        ),
        "de": (
            "🎬 {hook} — ein Moment, den man noch einmal sehen muss.",
            "✨ {hook} — Highlights aus dem Stream.",
            "👀 {hook} — schau bis zum Ende.",
        ),
    },
}

_FALLBACK_HOOKS: dict[str, str] = {
    "funny": "When the stream turns into a comedy show",
    "unexpected": "That plot twist came out of nowhere",
    "emotional": "You can feel the tension through the screen",
    "gameplay": "A big play in the middle of the game",
    "argument": "A heated debate on stream",
    "victory": "The moment of victory",
    "defeat": "When everything goes wrong",
    "statement": "An honest thought from the stream",
    "answer": "A simple question and a surprising answer",
    "reaction": "The reaction says it all",
    "chat": "When the chat takes over",
    "other": "A moment from the stream",
}

_HASHTAG_RE = re.compile(r"[^0-9a-zA-Z_а-яА-ЯёЁäöüÄÖÜß]+")
_WORD_RE = re.compile(r"[0-9a-zA-Zа-яА-ЯёЁäöüÄÖÜß]+")


@dataclass(frozen=True)
class GeneratedMetadata:
    title: str
    description: str
    alternative_descriptions: list[str]
    hashtags: list[str]
    language: str = "en"


def _sanitize_hook(title: str) -> str:
    cleaned = " ".join((title or "").split()).strip(" -—|")
    if not cleaned:
        return ""
    # Убираем emoji и слишком длинные заголовки, чтобы шаблон читался естественно
    cleaned = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" -—|:")
    if len(cleaned) > 70:
        cleaned = cleaned[:69].rstrip() + "…"
    return cleaned


def _keywords(text: str, limit: int = 4) -> list[str]:
    words = [word.lower() for word in _WORD_RE.findall(text or "")]
    counts = Counter(
        word
        for word in words
        if len(word) >= 4 and word not in _STOPWORDS and not word.isdigit()
    )
    ordered = sorted(counts.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    return [word for word, _ in ordered[:limit]]


def _ascii_tag(value: str) -> str:
    tag = re.sub(r"[^0-9a-zA-Z]", "", value).lower()
    return tag if 3 <= len(tag) <= 24 else ""


def _normalize_hashtag(raw: str) -> str:
    tag = _HASHTAG_RE.sub("", (raw or "").strip().lstrip("#"))
    return tag.lower()


def normalize_hashtags(raw: list[str] | str) -> list[str]:
    """Приводит список хэштегов к виду без «#», без дублей, не более 10 штук."""
    if isinstance(raw, str):
        parts = re.split(r"[\s,;]+", raw)
    else:
        parts = list(raw)
    result: list[str] = []
    for part in parts:
        tag = _normalize_hashtag(str(part))
        if tag and tag not in result:
            result.append(tag)
        if len(result) >= 10:
            break
    return result


def generate_metadata(
    *,
    category: str | None,
    transcript: str = "",
    title: str | None = None,
    streamer_name: str = "",
    auto_description: bool = True,
    auto_hashtags: bool = True,
) -> GeneratedMetadata:
    """Создаёт три варианта описания (EN/DE) и набор хэштегов."""
    category_key = category if category in _TEMPLATES else "other"
    templates = _TEMPLATES[category_key]

    hook = _sanitize_hook(title or "")
    if not hook:
        keywords = [word for word in _keywords(transcript, limit=6) if word.isascii()]
        hook = " ".join(keywords[:3]).title() if keywords else _FALLBACK_HOOKS[category_key]

    descriptions: list[str] = []
    if auto_description:
        for language in ("en", "de", "en_alt"):
            if language == "en_alt":
                text = templates["en"][1]
            else:
                text = templates[language][0]
            rendered = text.format(hook=hook).strip()
            if rendered not in descriptions:
                descriptions.append(rendered)
        # Второй английский вариант, если первый совпал (не должен, но на всякий случай)
        if len(descriptions) < 2:
            descriptions.append(templates["en"][2].format(hook=hook).strip())

    hashtags: list[str] = []
    if auto_hashtags:
        raw_tags: list[str] = []
        raw_tags.extend(CATEGORY_HASHTAGS.get(category_key, CATEGORY_HASHTAGS["other"]))
        if streamer_name and streamer_name.isascii():
            raw_tags.append(_ascii_tag(streamer_name))
        raw_tags.extend(("twitch", "clips", "fyp", "shorts"))
        for word in _keywords(f"{title or ''} {transcript}", limit=6):
            if word.isascii():
                raw_tags.append(_ascii_tag(word))
        hashtags = normalize_hashtags(raw_tags)[:8]

    short_title = _sanitize_hook(title or "") or _FALLBACK_HOOKS[category_key]
    if len(short_title) > 100:
        short_title = short_title[:99].rstrip() + "…"

    return GeneratedMetadata(
        title=short_title,
        description=descriptions[0] if descriptions else "",
        alternative_descriptions=descriptions[1:] if len(descriptions) > 1 else [],
        hashtags=hashtags,
        language="en",
    )


def build_caption(description: str | None, hashtags: list[str] | None, *, limit: int = 2200) -> str:
    """Собирает подпись для платформы, укладываясь в лимит символов."""
    text = " ".join((description or "").split())
    tags = normalize_hashtags(hashtags or [])
    tag_line = " ".join(f"#{tag}" for tag in tags)
    caption = f"{text}\n\n{tag_line}".strip() if tag_line else text
    if len(caption) <= limit:
        return caption
    if tag_line:
        # «…» + два перевода строки + строка хэштегов должны уместиться в лимит
        available = limit - len(tag_line) - 3
        if available >= 1:
            return f"{text[:available].rstrip()}…\n\n{tag_line}"
    return caption[: limit - 1].rstrip() + "…"
