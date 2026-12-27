"""Аккаунты социальных платформ: список, активный аккаунт, переключение.

На одну платформу (TikTok, Instagram, YouTube Shorts) можно подключить
несколько аккаунтов. Публикация по умолчанию идёт в активный аккаунт; владелец
переключает активный аккаунт в разделе «📤 Публикации».
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SocialAccount

PLATFORM_NAMES: dict[str, str] = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "youtube": "YouTube Shorts",
}
PLATFORMS: tuple[str, ...] = tuple(PLATFORM_NAMES)


class AccountError(RuntimeError):
    """Ошибка действия с аккаунтом (русский текст для пользователя)."""


def visible_accounts(session: Session, platform: str | None = None) -> list[SocialAccount]:
    """Подключённые и требующие переподключения аккаунты (без отключённых)."""
    stmt = (
        select(SocialAccount)
        .where(SocialAccount.connection_status != "disconnected")
        .order_by(SocialAccount.id.asc())
    )
    if platform is not None:
        stmt = stmt.where(SocialAccount.platform == platform)
    return list(session.scalars(stmt).all())


def get_active_account(session: Session, platform: str) -> SocialAccount | None:
    """Активный аккаунт платформы.

    Если активный аккаунт не подключён (например, токен истёк), но есть другой
    подключённый аккаунт этой платформы, предпочтение отдаётся подключённому.
    """
    accounts = visible_accounts(session, platform)
    if not accounts:
        return None
    connected = [account for account in accounts if account.connection_status == "connected"]
    for account in connected:
        if account.is_active:
            return account
    if connected:
        return connected[0]
    for account in accounts:
        if account.is_active:
            return account
    return accounts[0]


def get_account(
    session: Session, platform: str, account_id: int | None = None
) -> SocialAccount | None:
    """Аккаунт по id или активный аккаунт платформы."""
    if account_id is None:
        return get_active_account(session, platform)
    account = session.get(SocialAccount, account_id)
    if (
        account is None
        or account.platform != platform
        or account.connection_status == "disconnected"
    ):
        return None
    return account


def activate_account(session: Session, account: SocialAccount) -> SocialAccount:
    """Делает аккаунт активным на своей платформе (остальные — неактивны)."""
    for row in visible_accounts(session, account.platform):
        row.is_active = row.id == account.id
    account.is_active = True
    session.flush()
    return account


def set_active_account(session: Session, platform: str, account_id: int) -> SocialAccount:
    """Переключает активный аккаунт платформы (действие владельца)."""
    account = session.get(SocialAccount, account_id)
    if (
        account is None
        or account.platform != platform
        or account.connection_status == "disconnected"
    ):
        raise AccountError("Аккаунт не найден. Обновите раздел «📤 Публикации».")
    if account.connection_status != "connected":
        raise AccountError(
            "Нельзя выбрать активным аккаунт с истёкшим токеном. Подключите его заново."
        )
    return activate_account(session, account)


def ensure_active_account(session: Session, platform: str) -> SocialAccount | None:
    """Поддерживает инвариант: при наличии подключённых аккаунтов один активен."""
    accounts = visible_accounts(session, platform)
    connected = [account for account in accounts if account.connection_status == "connected"]
    chosen = next((account for account in connected if account.is_active), None)
    if chosen is None and connected:
        chosen = connected[0]
    changed = False
    for account in accounts:
        wanted = chosen is not None and account.id == chosen.id
        if bool(account.is_active) != wanted:
            account.is_active = wanted
            changed = True
    if changed:
        session.flush()
    return chosen
