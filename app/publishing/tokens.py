"""Шифрование OAuth-токенов социальных сетей (Fernet)."""

from __future__ import annotations

import json

from app.utils.config import Settings


class TokenCryptoError(RuntimeError):
    """Ошибка шифрования/расшифровки токенов (без раскрытия секретов)."""


def _fernet(settings: Settings):
    try:
        from cryptography.fernet import Fernet  # type: ignore[import-not-found]
    except Exception as exc:  # noqa: BLE001
        raise TokenCryptoError(
            "Для подключения TikTok/Instagram установите зависимость cryptography "
            "(pip install -r requirements.txt)."
        ) from exc

    if settings.token_encryption_key is None:
        raise TokenCryptoError(
            "Не задан TOKEN_ENCRYPTION_KEY. Сгенерируйте ключ командой "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "и добавьте его в .env."
        )
    raw_key = settings.token_encryption_key.get_secret_value().encode("utf-8")
    try:
        return Fernet(raw_key)
    except Exception as exc:  # noqa: BLE001
        raise TokenCryptoError(
            "TOKEN_ENCRYPTION_KEY некорректен. Нужен ключ Fernet (44 символа), "
            "сгенерированный командой из README."
        ) from exc


def encrypt_json(settings: Settings, payload: dict) -> str:
    fernet = _fernet(settings)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return fernet.encrypt(raw).decode("ascii")


def decrypt_json(settings: Settings, token: str) -> dict:
    fernet = _fernet(settings)
    try:
        raw = fernet.decrypt(token.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise TokenCryptoError(
            "Не удалось расшифровать сохранённый токен. Проверьте, что TOKEN_ENCRYPTION_KEY "
            "не менялся после подключения аккаунта; при необходимости подключите аккаунт заново."
        ) from exc
    if not isinstance(data, dict):
        raise TokenCryptoError("Повреждённые данные токена.")
    return data
