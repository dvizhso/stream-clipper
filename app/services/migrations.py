"""Применение миграций Alembic из кода приложения."""

from __future__ import annotations

from alembic import command
from alembic.config import Config

from app.utils.config import PROJECT_ROOT


def run_migrations(database_url: str) -> None:
    """Обновляет схему базы данных до последней версии (alembic upgrade head)."""
    alembic_cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    # ConfigParser использует % для интерполяции, поэтому экранируем его в URL
    alembic_cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(alembic_cfg, "head")
