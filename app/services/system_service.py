"""Управление глобальным состоянием системы (запуск и пауза)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import SystemState
from app.models.base import utcnow

SYSTEM_STATE_ID = 1


def get_state(session: Session) -> SystemState:
    """Возвращает единственную строку состояния, создавая её при необходимости."""
    state = session.get(SystemState, SYSTEM_STATE_ID)
    if state is None:
        state = SystemState(id=SYSTEM_STATE_ID, is_running=True, paused_at=None)
        session.add(state)
        session.flush()
    return state


def is_running(session: Session) -> bool:
    return bool(get_state(session).is_running)


def set_running(session: Session, running: bool) -> SystemState:
    """Запускает или ставит на паузу обработку новых задач."""
    state = get_state(session)
    state.is_running = running
    state.paused_at = None if running else utcnow()
    state.updated_at = utcnow()
    session.flush()
    return state
