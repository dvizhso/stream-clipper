"""OAuth-подключение аккаунтов TikTok и Instagram."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.context import AppContext
from app.models import OAuthState, SocialAccount
from app.models.base import utcnow
from app.models.social import OAUTH_STATE_TTL_MINUTES
from app.publishing.instagram import InstagramAPIError, InstagramClient
from app.publishing.publisher import PublishingError, _instagram_client, _tiktok_client
from app.publishing.tiktok import TikTokAPIError, TikTokClient
from app.publishing.tokens import TokenCryptoError, encrypt_json
from app.utils.config import Settings


class OAuthError(RuntimeError):
    """Ошибка подключения аккаунта (русский текст для пользователя)."""


def _cleanup_expired_states(session: Session) -> None:
    now = utcnow()
    session.execute(delete(OAuthState).where(OAuthState.expires_at < now))


def create_authorization_url(settings: Settings, session: Session, platform: str) -> str:
    """Создаёт одноразовый state в БД и возвращает ссылку авторизации платформы."""
    _cleanup_expired_states(session)
    state = secrets.token_urlsafe(32)
    session.add(
        OAuthState(
            platform=platform,
            state=state,
            expires_at=utcnow() + timedelta(minutes=OAUTH_STATE_TTL_MINUTES),
        )
    )
    session.flush()
    try:
        if platform == "tiktok":
            if not settings.tiktok_configured:
                raise OAuthError(
                    "TikTok не настроен: заполните TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET и "
                    "TIKTOK_REDIRECT_URI в .env и перезапустите бота."
                )
            client = _tiktok_client(settings)
            return client.build_authorize_url(state)
        if platform == "instagram":
            if not settings.instagram_configured:
                raise OAuthError(
                    "Instagram не настроен: заполните INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET и "
                    "INSTAGRAM_REDIRECT_URI в .env и перезапустите бота."
                )
            client = _instagram_client(settings)
            return client.build_authorize_url(state)
        raise OAuthError("Неизвестная платформа.")
    except PublishingError as exc:
        raise OAuthError(str(exc)) from exc


def consume_state(session: Session, platform: str, state: str) -> bool:
    """Проверяет и удаляет одноразовый state (защита от повторов и CSRF)."""
    if not state:
        return False
    row = session.scalar(
        select(OAuthState).where(OAuthState.state == state, OAuthState.platform == platform)
    )
    if row is None:
        return False
    session.delete(row)
    session.flush()
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=utcnow().tzinfo)
    return expires_at is None or expires_at >= utcnow()


def _upsert_account(
    session: Session,
    settings: Settings,
    platform: str,
    *,
    account_name: str | None,
    external_account_id: str | None,
    tokens: dict,
    expires_at,
) -> SocialAccount:
    try:
        encrypted = encrypt_json(settings, tokens)
    except TokenCryptoError as exc:
        raise OAuthError(str(exc)) from exc
    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == platform))
    if account is None:
        account = SocialAccount(platform=platform)
        session.add(account)
    account.account_name = (account_name or external_account_id or platform)[:128]
    account.external_account_id = external_account_id
    account.encrypted_tokens = encrypted
    account.token_expires_at = expires_at
    account.connection_status = "connected"
    session.flush()
    return account


async def complete_authorization(ctx: AppContext, platform: str, *, code: str, state: str) -> str:
    """Завершает OAuth: проверяет state, меняет code на токены и сохраняет аккаунт.

    Возвращает имя подключённого аккаунта для страницы успеха.
    """
    settings = ctx.settings
    with ctx.session() as session:
        valid_state = consume_state(session, platform, state)
    if not valid_state:
        raise OAuthError(
            "Ссылка авторизации устарела или уже использована. Вернитесь в Telegram и нажмите "
            "«Подключить» ещё раз."
        )
    if not code:
        raise OAuthError("Платформа не передала код авторизации. Попробуйте ещё раз.")

    if platform == "tiktok":
        client: TikTokClient | None = None
        try:
            client = _tiktok_client(settings)
            tokens = await client.exchange_code(code)
            account_name: str | None = None
            try:
                info = await client.get_user_info(tokens.access_token)
                account_name = (
                    str(info.get("username") or info.get("display_name"))
                    if (info.get("username") or info.get("display_name"))
                    else None
                )
            except TikTokAPIError:
                account_name = tokens.open_id
            payload = {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "open_id": tokens.open_id,
                "scope": tokens.scope,
            }
            expires_at = utcnow() + timedelta(seconds=max(60, tokens.expires_in or 86400))
        except (PublishingError, TikTokAPIError) as exc:
            raise OAuthError(str(exc)) from exc
        finally:
            if client is not None:
                await client.close()
        with ctx.session() as session:
            account = _upsert_account(
                session,
                settings,
                "tiktok",
                account_name=account_name,
                external_account_id=tokens.open_id,
                tokens=payload,
                expires_at=expires_at,
            )
            return account.account_name or "TikTok"

    if platform == "instagram":
        client_ig: InstagramClient | None = None
        try:
            client_ig = _instagram_client(settings)
            ig_account = await client_ig.exchange_code(code)
            payload = {
                "access_token": ig_account.page_access_token,
                "page_access_token": ig_account.page_access_token,
                "user_access_token": ig_account.user_access_token,
                "ig_user_id": ig_account.ig_user_id,
                "page_id": ig_account.page_id,
            }
            expires_at = (
                utcnow() + timedelta(seconds=max(60, ig_account.expires_in))
                if ig_account.expires_in
                else None
            )
        except (PublishingError, InstagramAPIError) as exc:
            raise OAuthError(str(exc)) from exc
        finally:
            if client_ig is not None:
                await client_ig.close()
        with ctx.session() as session:
            account = _upsert_account(
                session,
                settings,
                "instagram",
                account_name=ig_account.username or ig_account.ig_user_id,
                external_account_id=ig_account.ig_user_id,
                tokens=payload,
                expires_at=expires_at,
            )
            return account.account_name or "Instagram"

    raise OAuthError("Неизвестная платформа.")


def disconnect_account(session: Session, platform: str) -> None:
    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == platform))
    if account is None:
        return
    account.connection_status = "disconnected"
    account.encrypted_tokens = None
    account.account_name = None
    account.external_account_id = None
    account.token_expires_at = None
    session.flush()
