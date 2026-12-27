"""Сервис пользователей бота."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import User


def ensure_owner(
    session: Session,
    telegram_id: int,
    username: str | None = None,
    first_name: str | None = None,
) -> User:
    """Создаёт или обновляет запись владельца в таблице users."""
    user = session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = User(telegram_id=telegram_id, username=username, first_name=first_name)
        session.add(user)
    else:
        user.username = username
        user.first_name = first_name
    session.flush()
    return user
