"""Чтение, проверка и изменение настроек автоматизации."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Setting
from app.utils.defaults import SETTING_SPECS, SettingSpec


class UnknownSettingError(KeyError):
    """Настройка с таким ключом не предусмотрена."""


class InvalidSettingValueError(ValueError):
    """Значение не подходит для данной настройки."""


def _is_valid(spec: SettingSpec, value: Any) -> bool:
    if spec.is_toggle:
        return isinstance(value, bool)
    return any(type(value) is type(option) and value == option for option in spec.options)


def get_all_settings(session: Session) -> dict[str, Any]:
    """Возвращает действующие значения всех настроек.

    Если в БД сохранено некорректное значение, используется значение по умолчанию.
    """
    stored = {row.key: row.value for row in session.scalars(select(Setting)).all()}
    result: dict[str, Any] = {}
    for key, spec in SETTING_SPECS.items():
        value = stored.get(key, spec.default)
        result[key] = value if _is_valid(spec, value) else spec.default
    return result


def get_setting(session: Session, key: str) -> Any:
    if key not in SETTING_SPECS:
        raise UnknownSettingError(key)
    return get_all_settings(session)[key]


def set_setting(session: Session, key: str, value: Any) -> None:
    """Проверяет и сохраняет значение настройки."""
    spec = SETTING_SPECS.get(key)
    if spec is None:
        raise UnknownSettingError(key)
    if not _is_valid(spec, value):
        raise InvalidSettingValueError(key)
    row = session.get(Setting, key)
    if row is None:
        row = Setting(key=key, value=value)
        session.add(row)
    else:
        row.value = value
    session.flush()


def cycle_setting(session: Session, key: str) -> Any:
    """Переключает настройку на следующее допустимое значение и сохраняет его."""
    spec = SETTING_SPECS.get(key)
    if spec is None:
        raise UnknownSettingError(key)

    current = get_all_settings(session)[key]
    if spec.is_toggle:
        new_value: Any = not current
    else:
        index = spec.options.index(current)
        new_value = spec.options[(index + 1) % len(spec.options)]

    set_setting(session, key, new_value)
    return new_value
