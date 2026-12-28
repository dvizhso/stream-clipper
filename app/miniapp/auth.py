"""Проверка подписанных данных Telegram WebApp (initData).

Алгоритм из официальной документации Telegram:
1. secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token);
2. data_check_string — все полученные поля, кроме hash, отсортированные по
   имени в виде key=value и соединённые через перевод строки;
3. ожидаемый hash = HMAC_SHA256(secret_key, data_check_string) в hex;
4. сравниваем за постоянное время и проверяем, что user.id — владелец бота,
   а auth_date не старше допустимого возраста.

Сами данные initData и токен бота никогда не пишутся в лог.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

MAX_INIT_DATA_LENGTH = 8192
CLOCK_SKEW_SECONDS = 60


class MiniAppAuthError(Exception):
    """Ошибка проверки данных Telegram WebApp (русский текст для ответа API)."""

    status = 401


class MiniAppAccessError(MiniAppAuthError):
    """Подпись верна, но пользователь не является владельцем бота."""

    status = 403


@dataclass(frozen=True)
class MiniAppUser:
    """Проверенный пользователь Telegram, открывший мини-приложение."""

    id: int
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = None
    auth_date: int = 0

    def as_dict(self) -> dict[str, str]:
        return {
            "first_name": self.first_name or "",
            "last_name": self.last_name or "",
            "username": self.username or "",
            "language_code": self.language_code or "",
        }


def _secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def _optional_str(payload: dict, key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def validate_init_data(
    init_data: str,
    *,
    bot_token: str,
    owner_telegram_id: int,
    max_age_seconds: int = 86400,
    now: float | None = None,
) -> MiniAppUser:
    """Проверяет initData и возвращает пользователя либо выбрасывает MiniAppAuthError."""
    raw = (init_data or "").strip()
    if not raw:
        raise MiniAppAuthError("Не переданы данные авторизации Telegram. Откройте приложение из бота.")
    if len(raw) > MAX_INIT_DATA_LENGTH:
        raise MiniAppAuthError("Слишком длинные данные авторизации Telegram.")

    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=False)
    except ValueError as exc:
        raise MiniAppAuthError("Некорректные данные авторизации Telegram.") from exc

    data: dict[str, str] = {}
    for key, value in pairs:
        if not key or key in data:
            raise MiniAppAuthError("Некорректные данные авторизации Telegram.")
        data[key] = value

    received_hash = data.pop("hash", None)
    if not received_hash or len(received_hash) != 64:
        raise MiniAppAuthError("Не удалось проверить подпись Telegram. Откройте приложение заново из бота.")

    data_check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    expected_hash = hmac.new(
        _secret_key(bot_token),
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash.strip().lower()):
        raise MiniAppAuthError("Не удалось проверить подпись Telegram. Откройте приложение заново из бота.")

    try:
        auth_date = int(data.get("auth_date", ""))
    except (TypeError, ValueError) as exc:
        raise MiniAppAuthError("В данных Telegram нет времени авторизации.") from exc

    current = time.time() if now is None else float(now)
    if auth_date <= 0 or auth_date > current + CLOCK_SKEW_SECONDS:
        raise MiniAppAuthError("Некорректное время авторизации Telegram.")
    if max_age_seconds > 0 and current - auth_date > max_age_seconds:
        raise MiniAppAuthError(
            "Сессия мини-приложения устарела. Закройте и снова откройте приложение из Telegram."
        )

    user_raw = data.get("user")
    if not user_raw:
        raise MiniAppAuthError("В данных Telegram нет сведений о пользователе.")
    try:
        user_payload = json.loads(user_raw)
    except (TypeError, ValueError) as exc:
        raise MiniAppAuthError("Некорректные данные пользователя Telegram.") from exc
    if not isinstance(user_payload, dict):
        raise MiniAppAuthError("Некорректные данные пользователя Telegram.")

    try:
        user_id = int(user_payload.get("id"))
    except (TypeError, ValueError) as exc:
        raise MiniAppAuthError("Некорректный идентификатор пользователя Telegram.") from exc

    if user_id != int(owner_telegram_id):
        raise MiniAppAccessError("Доступ к приложению разрешён только владельцу бота.")

    return MiniAppUser(
        id=user_id,
        first_name=_optional_str(user_payload, "first_name"),
        last_name=_optional_str(user_payload, "last_name"),
        username=_optional_str(user_payload, "username"),
        language_code=_optional_str(user_payload, "language_code"),
        auth_date=auth_date,
    )
