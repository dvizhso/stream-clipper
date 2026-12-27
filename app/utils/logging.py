"""Настройка логирования с записью в файл и защитой от утечки секретов."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_BOT_TOKEN_RE = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b")
_AUTH_HEADER_RE = re.compile(r"(?i)(authorization\s*[:=]\s*)(\S+)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_REDACTED = "[СКРЫТО]"


def redact_secrets(text: str) -> str:
    """Убирает из строки токены бота и заголовки авторизации."""
    text = _BOT_TOKEN_RE.sub(_REDACTED, text)
    text = _BEARER_RE.sub("Bearer " + _REDACTED, text)
    text = _AUTH_HEADER_RE.sub(lambda match: match.group(1) + _REDACTED, text)
    return text


class SecretRedactionFilter(logging.Filter):
    """Фильтр, который маскирует секреты в сообщениях логов."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - защита от некорректного форматирования
            message = str(record.msg)
        record.msg = redact_secrets(message)
        record.args = ()
        return True


def ensure_storage_dirs(storage_dir: Path) -> None:
    """Создаёт структуру папок для источников, нарезок, баннеров, логов и БД."""
    for name in (
        "sources",
        "incoming",
        "clips",
        "thumbnails",
        "banners",
        "temporary",
        "exports",
        "logs",
        "data",
    ):
        (storage_dir / name).mkdir(parents=True, exist_ok=True)


def configure_logging(
    storage_dir: Path,
    level: str = "INFO",
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 5,
) -> None:
    """Настраивает консоль и вращающийся файл storage/logs/app.log."""
    logs_dir = storage_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(_LOG_FORMAT)
    redaction = SecretRedactionFilter()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redaction)

    file_handler = RotatingFileHandler(
        logs_dir / "app.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redaction)

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    root.addHandler(console_handler)
    root.addHandler(file_handler)

    # Подробные технические логи клиентов не нужны в обычном режиме
    logging.getLogger("aiogram.event").setLevel(logging.INFO)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
