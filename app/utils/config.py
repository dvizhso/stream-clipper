"""Загрузка и проверка конфигурации приложения из переменных окружения и .env."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_BOT_TOKEN_PATTERN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
_ALLOWED_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_ALLOWED_SPEECH_PROVIDERS = ("local", "none")


def _optional_secret(value: object) -> SecretStr | None:
    """Пустая строка из .env превращается в None, иначе — в SecretStr."""
    if value is None:
        return None
    if isinstance(value, SecretStr):
        raw = value.get_secret_value().strip()
    else:
        raw = str(value).strip()
    return SecretStr(raw) if raw else None


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    return raw or None


def _clean_url(value: object, *, trailing_slash: bool = True) -> str | None:
    raw = _optional_str(value)
    if raw is None:
        return None
    if not raw.startswith(("http://", "https://")):
        raise ValueError("адрес должен начинаться с http:// или https://")
    return raw.rstrip("/") if trailing_slash else raw


class Settings(BaseSettings):
    """Настройки приложения.

    Обязательные поля: BOT_TOKEN и OWNER_TELEGRAM_ID.
    Остальные параметры имеют безопасные значения по умолчанию.
    Интеграции (Twitch, TikTok, Instagram, распознавание речи) необязательны:
    без них бот запускается, а соответствующие разделы честно сообщают,
    какие переменные нужно заполнить.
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
    max_upload_size_mb: int = Field(default=4096, gt=0, le=65536)

    # --- Логирование ---
    log_level: str = Field(default="INFO")
    log_max_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    log_backup_count: int = Field(default=5, ge=1)

    # --- FFmpeg (этапы 3–4) ---
    ffmpeg_binary: str = Field(default="ffmpeg")
    ffprobe_binary: str = Field(default="ffprobe")
    ffmpeg_timeout_seconds: int = Field(default=1800, gt=10)

    # --- Анализ моментов (этап 3) ---
    speech_provider: str = Field(default="local")
    whisper_model: str = Field(default="small")
    whisper_device: str = Field(default="cpu")
    whisper_compute_type: str = Field(default="int8")
    whisper_language: str | None = Field(default=None)
    highlight_weight_emotion: float = Field(default=1.0, ge=0, le=2)
    highlight_weight_unexpectedness: float = Field(default=1.0, ge=0, le=2)
    highlight_weight_context: float = Field(default=1.0, ge=0, le=2)
    highlight_weight_narrative: float = Field(default=1.0, ge=0, le=2)
    highlight_weight_short_form: float = Field(default=1.0, ge=0, le=2)
    max_clips_per_stream: int = Field(default=3, ge=1, le=10)

    # --- Twitch API (этап 2, бесплатно) ---
    twitch_client_id: str | None = Field(default=None)
    twitch_client_secret: SecretStr | None = Field(default=None)
    twitch_api_base_url: str = Field(default="https://api.twitch.tv")
    twitch_redirect_uri: str = Field(default="http://localhost:8080/twitch/callback")

    # --- TikTok Content Posting API (этап 6) ---
    tiktok_client_key: str | None = Field(default=None)
    tiktok_client_secret: SecretStr | None = Field(default=None)
    tiktok_redirect_uri: str = Field(default="http://localhost:8080/tiktok/callback")
    tiktok_privacy_level: str = Field(default="SELF_ONLY")
    tiktok_api_base_url: str = Field(default="https://open.tiktokapis.com")
    tiktok_auth_base_url: str = Field(default="https://www.tiktok.com")

    # --- Instagram Graph API (этап 6) ---
    instagram_app_id: str | None = Field(default=None)
    instagram_app_secret: SecretStr | None = Field(default=None)
    instagram_redirect_uri: str = Field(default="http://localhost:8080/instagram/callback")
    instagram_api_base_url: str = Field(default="https://graph.facebook.com")
    instagram_oauth_base_url: str = Field(default="https://www.facebook.com")
    instagram_api_version: str = Field(default="v21.0")
    instagram_public_media_base_url: str | None = Field(
        default=None,
        description="Публичный HTTPS-адрес этого сервера (через домен/туннель) для отдачи Reels",
    )

    # --- YouTube Data API v3: публикация Shorts (этап 7) ---
    youtube_client_id: str | None = Field(default=None)
    youtube_client_secret: SecretStr | None = Field(default=None)
    youtube_redirect_uri: str = Field(default="http://localhost:8080/youtube/callback")
    youtube_api_base_url: str = Field(default="https://www.googleapis.com")
    youtube_oauth_base_url: str = Field(default="https://oauth2.googleapis.com")
    youtube_privacy_status: str = Field(default="private")
    youtube_category_id: str = Field(default="22")

    # --- OAuth callback, Mini App и отдача файлов ---
    oauth_callback_host: str = Field(default="127.0.0.1")
    oauth_callback_port: int = Field(default=8080, ge=1, le=65535)
    token_encryption_key: SecretStr | None = Field(
        default=None,
        description="Ключ Fernet для шифрования OAuth-токенов социальных сетей",
    )
    mini_app_url: str | None = Field(
        default=None,
        description=(
            "Публичный HTTPS-адрес этого сервера (домен или туннель) для Telegram Mini App; "
            "бот открывает по нему /app/"
        ),
    )
    mini_app_auth_max_age_seconds: int = Field(default=86400, ge=60, le=604800)

    # ------------------------------------------------------------------
    # Валидаторы
    # ------------------------------------------------------------------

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

    @field_validator("speech_provider")
    @classmethod
    def _validate_speech_provider(cls, value: str) -> str:
        provider = str(value).strip().lower()
        if provider not in _ALLOWED_SPEECH_PROVIDERS:
            raise ValueError(
                f"SPEECH_PROVIDER должен быть одним из: {', '.join(_ALLOWED_SPEECH_PROVIDERS)}"
            )
        return provider

    @field_validator("whisper_language", mode="before")
    @classmethod
    def _clean_whisper_language(cls, value: object) -> str | None:
        raw = _optional_str(value)
        if raw is None:
            return None
        raw = raw.lower()
        if raw == "auto":
            return None
        return raw

    @field_validator(
        "twitch_client_id",
        "tiktok_client_key",
        "instagram_app_id",
        "youtube_client_id",
        mode="before",
    )
    @classmethod
    def _clean_optional_ids(cls, value: object) -> str | None:
        return _optional_str(value)

    @field_validator(
        "twitch_client_secret",
        "tiktok_client_secret",
        "instagram_app_secret",
        "youtube_client_secret",
        "token_encryption_key",
        mode="before",
    )
    @classmethod
    def _clean_optional_secrets(cls, value: object) -> SecretStr | None:
        return _optional_secret(value)

    @field_validator(
        "twitch_api_base_url",
        "tiktok_api_base_url",
        "instagram_api_base_url",
        "youtube_api_base_url",
        mode="before",
    )
    @classmethod
    def _clean_api_urls(cls, value: object) -> str:
        cleaned = _clean_url(value)
        if cleaned is None:
            raise ValueError("адрес API обязателен")
        return cleaned

    @field_validator(
        "tiktok_auth_base_url",
        "instagram_oauth_base_url",
        "instagram_public_media_base_url",
        "youtube_oauth_base_url",
        "twitch_redirect_uri",
        "tiktok_redirect_uri",
        "instagram_redirect_uri",
        "youtube_redirect_uri",
        mode="before",
    )
    @classmethod
    def _clean_url_fields(cls, value: object) -> str | None:
        if value is None or not str(value).strip():
            return None
        return _clean_url(value)

    @field_validator("mini_app_url", mode="before")
    @classmethod
    def _validate_mini_app_url(cls, value: object) -> str | None:
        raw = _optional_str(value)
        if raw is None:
            return None
        cleaned = raw.rstrip("/")
        if not cleaned.startswith("https://"):
            raise ValueError(
                "MINI_APP_URL должен начинаться с https:// — Telegram открывает мини-приложения только по HTTPS"
            )
        if len(cleaned) <= len("https://") or "." not in cleaned[len("https://"):]:
            raise ValueError("MINI_APP_URL должен содержать домен, например https://clips.example.com")
        return cleaned

    @field_validator("tiktok_privacy_level")
    @classmethod
    def _normalize_privacy(cls, value: str) -> str:
        return str(value).strip().upper()

    @field_validator("youtube_privacy_status")
    @classmethod
    def _validate_youtube_privacy(cls, value: str) -> str:
        privacy = str(value).strip().lower()
        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("YOUTUBE_PRIVACY_STATUS должен быть private, unlisted или public")
        return privacy

    @field_validator("youtube_category_id")
    @classmethod
    def _validate_youtube_category(cls, value: str) -> str:
        raw = str(value).strip()
        if not raw.isdigit():
            raise ValueError("YOUTUBE_CATEGORY_ID должен быть числовым ID категории YouTube")
        return raw

    @field_validator("ffmpeg_binary", "ffprobe_binary")
    @classmethod
    def _clean_binary_name(cls, value: str) -> str:
        raw = str(value).strip()
        if not raw:
            raise ValueError("путь к FFmpeg/ffprobe не может быть пустым")
        return raw

    @field_validator("whisper_model", "whisper_device", "whisper_compute_type")
    @classmethod
    def _clean_whisper_strings(cls, value: str) -> str:
        return str(value).strip() or "small"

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

    # ------------------------------------------------------------------
    # Удобные свойства
    # ------------------------------------------------------------------

    @property
    def twitch_configured(self) -> bool:
        return bool(self.twitch_client_id and self.twitch_client_secret)

    @property
    def tiktok_configured(self) -> bool:
        return bool(
            self.tiktok_client_key
            and self.tiktok_client_secret
            and self.tiktok_redirect_uri
        )

    @property
    def instagram_configured(self) -> bool:
        return bool(
            self.instagram_app_id
            and self.instagram_app_secret
            and self.instagram_redirect_uri
        )

    @property
    def youtube_configured(self) -> bool:
        return bool(
            self.youtube_client_id
            and self.youtube_client_secret
            and self.youtube_redirect_uri
        )

    @property
    def mini_app_entry_url(self) -> str | None:
        """Полный адрес страницы Mini App для кнопки меню Telegram."""
        if not self.mini_app_url:
            return None
        if self.mini_app_url.endswith("/app"):
            return self.mini_app_url + "/"
        return self.mini_app_url + "/app/"

    @property
    def highlight_weights(self) -> dict[str, float]:
        return {
            "emotion": self.highlight_weight_emotion,
            "unexpectedness": self.highlight_weight_unexpectedness,
            "context": self.highlight_weight_context,
            "narrative": self.highlight_weight_narrative,
            "short_form": self.highlight_weight_short_form,
        }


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
