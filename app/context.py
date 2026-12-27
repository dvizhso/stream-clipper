"""Контекст приложения: настройки, подключение к БД и фабрика сессий."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.services.db import create_db_engine, create_session_factory, session_scope
from app.utils.config import Settings
from app.utils.logging import ensure_storage_dirs


@dataclass
class AppContext:
    """Общие зависимости, которые получают сервисы и обработчики бота."""

    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]

    @classmethod
    def create(cls, settings: Settings) -> "AppContext":
        ensure_storage_dirs(settings.storage_dir)
        engine = create_db_engine(settings.database_url)
        return cls(
            settings=settings,
            engine=engine,
            session_factory=create_session_factory(engine),
        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        with session_scope(self.session_factory) as session:
            yield session

    def dispose(self) -> None:
        self.engine.dispose()
