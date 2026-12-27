"""OAuth-подключение аккаунтов TikTok, Instagram и YouTube Shorts.

На одну платформу можно подключить несколько аккаунтов: каждый новый проход
OAuth создаёт отдельную запись SocialAccount (или обновляет существующую с тем
же external_account_id) и делает её активной.
"""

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
from app.publishing.publisher import (
    PublishingError,
    _instagram_client,
    _tiktok_client,
    _youtube_client,
)
from app.publishing.tiktok import TikTokAPIError, TikTokClient
from app.publishing.tokens import TokenCryptoError, decrypt_json, encrypt_json
from app.publishing.youtube import YouTubeAPIError, YouTubeClient
from app.services.account_service import (
    activate_account,
    ensure_active_account,
    get_account,
)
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
        if platform == "youtube":
            if not settings.youtube_configured:
                raise OAuthError(
                    "YouTube не настроен: заполните YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET и "
                    "YOUTUBE_REDIRECT_URI в .env и перезапустите бота."
                )
            client = _youtube_client(settings)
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


def _find_existing_account(
    session: Session,
    platform: str,
    *,
    external_account_id: str | None,
    account_name: str | None,
) -> SocialAccount | None:
    """Ищет уже существующую запись аккаунта, чтобы не создавать дубликат.

    Тот же аккаунт определяется по (платформа, external_account_id). Если
    платформа не вернула ID, допускается совпадение по имени — только для
    отключённых записей, чтобы не перепутать два разных аккаунта.
    """
    if external_account_id:
        return session.scalar(
            select(SocialAccount).where(
                SocialAccount.platform == platform,
                SocialAccount.external_account_id == external_account_id,
            )
        )
    if account_name:
        return session.scalar(
            select(SocialAccount).where(
                SocialAccount.platform == platform,
                SocialAccount.account_name == account_name[:128],
                SocialAccount.connection_status == "disconnected",
            )
        )
    return None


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
    account = _find_existing_account(
        session,
        platform,
        external_account_id=external_account_id,
        account_name=account_name,
    )
    if account is None:
        account = SocialAccount(platform=platform)
        session.add(account)
        session.flush()
    # Google может не прислать refresh_token при повторном согласии — сохраняем
    # ранее выданный refresh_token этого же аккаунта.
    if not tokens.get("refresh_token") and account.encrypted_tokens:
        try:
            old_tokens = decrypt_json(settings, account.encrypted_tokens)
        except TokenCryptoError:
            old_tokens = {}
        if old_tokens.get("refresh_token"):
            tokens = {**tokens, "refresh_token": old_tokens["refresh_token"]}
    try:
        encrypted = encrypt_json(settings, tokens)
    except TokenCryptoError as exc:
        raise OAuthError(str(exc)) from exc
    account.account_name = (account_name or external_account_id or platform)[:128]
    account.external_account_id = external_account_id
    account.encrypted_tokens = encrypted
    account.token_expires_at = expires_at
    account.connection_status = "connected"
    session.flush()
    activate_account(session, account)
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

    if platform == "youtube":
        client_yt: YouTubeClient | None = None
        try:
            client_yt = _youtube_client(settings)
            yt_tokens = await client_yt.exchange_code(code)
            info = await client_yt.get_account_info(yt_tokens.access_token)
            external_id = info.external_id
            if not external_id:
                raise OAuthError(
                    "Не удалось определить канал YouTube для подключённого Google-аккаунта. "
                    "Убедитесь, что у аккаунта есть канал YouTube, и попробуйте ещё раз."
                )
            payload = {
                "access_token": yt_tokens.access_token,
                "refresh_token": yt_tokens.refresh_token,
                "scope": yt_tokens.scope,
                "channel_id": info.channel_id,
                "email": info.email,
                "google_sub": info.google_sub,
            }
            expires_at = utcnow() + timedelta(seconds=max(60, yt_tokens.expires_in or 3600))
            account_name = info.display_name or external_id
        except (PublishingError, YouTubeAPIError) as exc:
            raise OAuthError(str(exc)) from exc
        finally:
            if client_yt is not None:
                await client_yt.close()
        with ctx.session() as session:
            account = _upsert_account(
                session,
                settings,
                "youtube",
                account_name=account_name,
                external_account_id=external_id,
                tokens=payload,
                expires_at=expires_at,
            )
            return account.account_name or "YouTube"

    raise OAuthError("Неизвестная платформа.")


def disconnect_account(session: Session, platform: str, account_id: int | None = None) -> None:
    """Отключает аккаунт платформы (конкретный или активный) и удаляет его токены.

    Имя и внешний ID аккаунта сохраняются в отключённой записи, чтобы повторное
    подключение того же аккаунта обновляло её, а история публикаций не терялась.
    """
    account = get_account(session, platform, account_id)
    if account is None and account_id is None:
        account = session.scalar(
            select(SocialAccount)
            .where(SocialAccount.platform == platform)
            .order_by(SocialAccount.id.asc())
            .limit(1)
        )
    if account is None or account.connection_status == "disconnected":
        return
    account.connection_status = "disconnected"
    account.encrypted_tokens = None
    account.token_expires_at = None
    account.is_active = False
    session.flush()
    ensure_active_account(session, platform)


logger = logging.getLogger(__name__)
