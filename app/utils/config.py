"""Загрузка и проверка конфигурации приложения из переменных окружения и .env."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_BOT_TOKEN_PATTERN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
_ALLOWED_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class Settings(BaseSettings):
    """Настройки приложения.

    Обязательные поля: BOT_TOKEN и OWNER_TELEGRAM_ID.
    Остальные параметры имеют безопасные значения по умолчанию.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Telegram ---
    bot_token: SecretStr = Field(description="Токен Telegram-бота от @BotFather")
    owner_telegram_id: int = Field(gt=0, description="Telegram user ID владельца")
    telegram_api_base_url: str | None = Field(
        default=None,
        description="Необязательный адрес своего Telegram Bot API (тесты, локальный сервер)",
    )

    # --- База данных и файлы ---
    database_url: str = Field(default="sqlite:///storage/data/app.db")
    storage_dir: Path = Field(default=Path("storage"))

    # --- Логирование ---
    log_level: str = Field(default="INFO")
    log_max_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    log_backup_count: int = Field(default=5, ge=1)

    @field_validator("bot_token")
    @classmethod
    def _validate_bot_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not _BOT_TOKEN_PATTERN.match(raw):
            raise ValueError(
                "BOT_TOKEN должен иметь вид «123456789:AA...» — токен из @BotFather"
            )
        return SecretStr(raw)

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        level = str(value).strip().upper()
        if level not in _ALLOWED_LOG_LEVELS:
            raise ValueError(f"LOG_LEVEL должен быть одним из: {', '.join(_ALLOWED_LOG_LEVELS)}")
        return level

    @field_validator("telegram_api_base_url")
    @classmethod
    def _validate_api_base_url(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        url = str(value).strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("TELEGRAM_API_BASE_URL должен начинаться с http:// или https://")
        return url

    @model_validator(mode="after")
    def _normalize_paths(self) -> "Settings":
        """Приводит относительные пути к PROJECT_ROOT, чтобы запуск из любой папки работал одинаково."""
        if not self.storage_dir.is_absolute():
            self.storage_dir = (PROJECT_ROOT / self.storage_dir).resolve()

        url = self.database_url.strip()
        if url.startswith("sqlite:///") and not url.startswith("sqlite:////"):
            raw_path = url[len("sqlite:///"):]
            if raw_path and raw_path != ":memory:":
                path = Path(raw_path)
                if not path.is_absolute():
                    url = "sqlite:///" + (PROJECT_ROOT / path).resolve().as_posix()
        self.database_url = url
        return self


def load_settings() -> Settings:
    """Читает настройки из окружения и файла .env."""
    return Settings()


def describe_config_error(exc: ValidationError) -> str:
    """Короткое русское сообщение об ошибке конфигурации без раскрытия секретов."""
    fields: set[str] = set()
    for error in exc.errors():
        location = error.get("loc") or ()
        if location:
            fields.add(str(location[0]).upper())
    names = ", ".join(sorted(fields)) or "BOT_TOKEN, OWNER_TELEGRAM_ID"
    return (
        "Ошибка конфигурации: проверьте переменные "
        f"{names} в файле .env (образец — .env.example).\n"
        "BOT_TOKEN — токен от @BotFather, OWNER_TELEGRAM_ID — ваш числовой Telegram ID."
    )
