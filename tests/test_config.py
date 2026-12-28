"""Тесты конфигурации."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.utils.config import PROJECT_ROOT, Settings, describe_config_error
from tests.conftest import TEST_BOT_TOKEN


def test_bot_token_is_masked_in_repr():
    settings = Settings(_env_file=None, bot_token=TEST_BOT_TOKEN, owner_telegram_id=1)

    assert TEST_BOT_TOKEN not in repr(settings)
    assert TEST_BOT_TOKEN not in str(settings)
    assert settings.bot_token.get_secret_value() == TEST_BOT_TOKEN


def test_invalid_bot_token_is_rejected():
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, bot_token="not-a-token", owner_telegram_id=1)

    message = describe_config_error(exc_info.value)
    assert "BOT_TOKEN" in message
    assert "not-a-token" not in message


def test_owner_telegram_id_must_be_positive():
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, bot_token=TEST_BOT_TOKEN, owner_telegram_id=0)

    assert "OWNER_TELEGRAM_ID" in describe_config_error(exc_info.value)


def test_relative_paths_are_resolved_from_project_root():
    settings = Settings(_env_file=None, bot_token=TEST_BOT_TOKEN, owner_telegram_id=1)

    assert settings.storage_dir == (PROJECT_ROOT / "storage").resolve()
    expected_db = "sqlite:///" + (PROJECT_ROOT / "storage" / "data" / "app.db").resolve().as_posix()
    assert settings.database_url == expected_db


def test_api_base_url_is_normalized():
    settings = Settings(
        _env_file=None,
        bot_token=TEST_BOT_TOKEN,
        owner_telegram_id=1,
        telegram_api_base_url="http://127.0.0.1:8081/",
    )
    assert settings.telegram_api_base_url == "http://127.0.0.1:8081"


def test_api_base_url_rejects_other_schemes():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=1,
            telegram_api_base_url="ftp://127.0.0.1:8081",
        )


def test_youtube_settings_defaults_and_validation():
    settings = Settings(_env_file=None, bot_token=TEST_BOT_TOKEN, owner_telegram_id=1)
    assert settings.youtube_configured is False
    assert settings.youtube_privacy_status == "private"
    assert settings.youtube_category_id == "22"
    assert settings.youtube_redirect_uri == "http://localhost:8080/youtube/callback"

    configured = Settings(
        _env_file=None,
        bot_token=TEST_BOT_TOKEN,
        owner_telegram_id=1,
        youtube_client_id="client-id",
        youtube_client_secret="super-secret",
        youtube_privacy_status="PUBLIC",
        youtube_category_id="24",
    )
    assert configured.youtube_configured is True
    assert configured.youtube_privacy_status == "public"
    assert configured.youtube_category_id == "24"
    assert "super-secret" not in repr(configured)
    assert "super-secret" not in str(configured)

    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=1,
            youtube_privacy_status="friends_only",
        )
    assert "YOUTUBE_PRIVACY_STATUS" in describe_config_error(exc_info.value)

    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=1,
            youtube_category_id="people-and-blogs",
        )
    assert "YOUTUBE_CATEGORY_ID" in describe_config_error(exc_info.value)


def test_mini_app_url_requires_https_and_builds_entry_url():
    default = Settings(_env_file=None, bot_token=TEST_BOT_TOKEN, owner_telegram_id=1)
    assert default.mini_app_url is None
    assert default.mini_app_entry_url is None

    root = Settings(
        _env_file=None,
        bot_token=TEST_BOT_TOKEN,
        owner_telegram_id=1,
        mini_app_url="https://clips.example.com/",
    )
    assert root.mini_app_url == "https://clips.example.com"
    assert root.mini_app_entry_url == "https://clips.example.com/app/"

    full = Settings(
        _env_file=None,
        bot_token=TEST_BOT_TOKEN,
        owner_telegram_id=1,
        mini_app_url="https://clips.example.com/app/",
    )
    assert full.mini_app_entry_url == "https://clips.example.com/app/"

    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=1,
            mini_app_url="http://clips.example.com",
        )
    assert "MINI_APP_URL" in describe_config_error(exc_info.value)
