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
