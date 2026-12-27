"""Общие фикстуры тестов."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.context import AppContext
from app.services.migrations import run_migrations
from app.services.system_service import get_state
from app.services.user_service import ensure_owner
from app.utils.config import Settings
from app.utils.logging import configure_logging, ensure_storage_dirs

TEST_BOT_TOKEN = "123456789:AAHkTestTokenForLocalBotApiServer_123456"
OWNER_ID = 777000111
STRANGER_ID = 555000222


def make_settings(tmp_path: Path, **overrides) -> Settings:
    """Тестовые настройки с отдельной базой и папкой storage."""
    storage = tmp_path / "storage"
    db_path = tmp_path / "test.db"
    params: dict = {
        "_env_file": None,
        "bot_token": TEST_BOT_TOKEN,
        "owner_telegram_id": OWNER_ID,
        "database_url": "sqlite:///" + db_path.as_posix(),
        "storage_dir": storage,
        "log_level": "WARNING",
    }
    params.update(overrides)
    return Settings(**params)


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture()
def ctx(settings: Settings):
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)

    context = AppContext.create(settings)
    with context.session() as session:
        get_state(session)
        ensure_owner(session, settings.owner_telegram_id)

    try:
        yield context
    finally:
        context.dispose()
