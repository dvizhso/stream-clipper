"""Оркестрация публикации нарезки в TikTok или Instagram.

Публикация запускается только по подтверждённой записи Publication со статусом
pending (её создаёт владелец кнопкой «Подтвердить публикацию»). Успех фиксируется
только после подтверждения со стороны API платформы.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.context import AppContext
from app.metadata.captions import build_caption
from app.models import Clip, ClipMetadata, ClipSettings, Publication, SocialAccount
from app.models.base import utcnow
from app.publishing.instagram import InstagramAPIError, InstagramClient
from app.publishing.tiktok import TikTokAPIError, TikTokClient
from app.publishing.tokens import TokenCryptoError, decrypt_json, encrypt_json
from app.services.settings_service import get_all_settings
from app.services.storage import storage_path

logger = logging.getLogger(__name__)


class PublishingError(RuntimeError):
    """Ошибка публикации с понятным владельцу русским текстом."""


class PublishingAuthError(PublishingError):
    """Аккаунт платформы не подключён или токен недействителен."""


@dataclass(frozen=True)
class PublishOutcome:
    platform: str
    external_post_id: str
    external_url: str | None = None


def _caption_for(session, clip_id: int, *, limit: int) -> str:
    row = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip_id))
    if row is None:
        return ""
    return build_caption(row.description, list(row.hashtags or []), limit=limit)


def _tiktok_client(settings) -> TikTokClient:
    if not settings.tiktok_configured:
        raise PublishingAuthError(
            "TikTok не настроен: заполните TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET и "
            "TIKTOK_REDIRECT_URI в .env."
        )
    return TikTokClient(
        settings.tiktok_client_key or "",
        settings.tiktok_client_secret.get_secret_value() if settings.tiktok_client_secret else "",
        api_base_url=settings.tiktok_api_base_url,
        auth_base_url=settings.tiktok_auth_base_url or "https://www.tiktok.com",
        redirect_uri=settings.tiktok_redirect_uri or "",
    )


def _instagram_client(settings) -> InstagramClient:
    if not settings.instagram_configured:
        raise PublishingAuthError(
            "Instagram не настроен: заполните INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET и "
            "INSTAGRAM_REDIRECT_URI в .env."
        )
    return InstagramClient(
        settings.instagram_app_id or "",
        settings.instagram_app_secret.get_secret_value() if settings.instagram_app_secret else "",
        api_base_url=settings.instagram_api_base_url,
        oauth_base_url=settings.instagram_oauth_base_url or "https://www.facebook.com",
        api_version=settings.instagram_api_version,
        redirect_uri=settings.instagram_redirect_uri or "",
    )


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite возвращает даты без часового пояса — приводим к UTC для сравнений."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _load_account(session, platform: str) -> SocialAccount:
    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == platform))
    if account is None or account.connection_status == "disconnected":
        raise PublishingAuthError(
            f"Аккаунт {platform} не подключён. Откройте «📤 Публикации» и подключите его."
        )
    if account.connection_status == "expired":
        raise PublishingAuthError(
            f"Срок действия токена {platform} истёк. Подключите аккаунт заново в разделе «📤 Публикации»."
        )
    if not account.encrypted_tokens:
        raise PublishingAuthError(f"Для аккаунта {platform} нет сохранённых токенов. Подключите его заново.")
    return account


async def publish_publication(ctx: AppContext, publication_id: int) -> PublishOutcome:
    """Выполняет публикацию одной записи Publication (статус уже «publishing»)."""
    settings = ctx.settings
    with ctx.session() as session:
        publication = session.get(Publication, publication_id)
        if publication is None:
            raise PublishingError("Запись о публикации не найдена.")
        platform = publication.platform
        clip = session.get(Clip, publication.clip_id)
        if clip is None:
            raise PublishingError("Нарезка для публикации не найдена.")
        if not clip.file_path:
            raise PublishingError("У нарезки нет готового видеофайла.")
        try:
            clip_path = storage_path(settings, clip.file_path)
        except Exception as exc:  # noqa: BLE001
            raise PublishingError("Некорректный путь к файлу нарезки.") from exc
        if not clip_path.exists():
            raise PublishingError("Файл нарезки не найден в storage/clips.")
        account = _load_account(session, platform)
        try:
            tokens = decrypt_json(settings, account.encrypted_tokens or "")
        except TokenCryptoError as exc:
            raise PublishingAuthError(str(exc)) from exc
        values = get_all_settings(session)
        if platform == "tiktok" and not values["tiktok_publishing_enabled"]:
            raise PublishingError("Публикация в TikTok отключена в настройках.")
        if platform == "instagram" and not values["instagram_publishing_enabled"]:
            raise PublishingError("Публикация в Instagram отключена в настройках.")
        caption = _caption_for(
            session, clip.id, limit=150 if platform == "tiktok" else 2200
        )
        clip_duration = clip.duration
        account_id = account.id
        ig_user_id = account.external_account_id
        expires_at = _as_utc(account.token_expires_at)
        now = utcnow()

    if platform == "tiktok":
        outcome = await _publish_tiktok(
            ctx, account_id, tokens, clip_path, caption, clip_duration, expires_at, now
        )
    elif platform == "instagram":
        if not ig_user_id:
            raise PublishingAuthError(
                "В аккаунте Instagram не сохранён ID профессионального аккаунта. Подключите аккаунт заново."
            )
        if expires_at is not None and expires_at <= now:
            raise PublishingAuthError(
                "Срок действия токена Instagram истёк. Подключите аккаунт заново в разделе «📤 Публикации»."
            )
        outcome = await _publish_instagram(ctx, tokens, ig_user_id, clip_path, clip.id, caption)

    with ctx.session() as session:
        account = session.get(SocialAccount, account_id)
        if account is not None and account.connection_status != "connected":
            # Публикация удалась, значит токен рабочий
            account.connection_status = "connected"
    return outcome


async def _publish_tiktok(
    ctx: AppContext,
    account_id: int,
    tokens: dict,
    clip_path,
    caption: str,
    clip_duration: float | None,
    expires_at,
    now,
) -> PublishOutcome:
    settings = ctx.settings
    access_token = str(tokens.get("access_token") or "")
    refresh_token = tokens.get("refresh_token")
    if not access_token:
        raise PublishingAuthError("В сохранённых данных TikTok нет access_token. Подключите аккаунт заново.")
    client = _tiktok_client(settings)
    try:
        # Обновляем токен заранее, если срок истекает в ближайшие 5 минут
        if refresh_token and expires_at is not None and expires_at <= now + timedelta(minutes=5):
            try:
                refreshed = await client.refresh_tokens(str(refresh_token))
            except TikTokAPIError as exc:
                raise PublishingAuthError(f"Не удалось обновить токен TikTok: {exc}") from exc
            access_token = refreshed.access_token
            tokens = {
                "access_token": refreshed.access_token,
                "refresh_token": refreshed.refresh_token or refresh_token,
                "open_id": refreshed.open_id or tokens.get("open_id"),
                "scope": refreshed.scope or tokens.get("scope"),
            }
            with ctx.session() as session:
                account = session.get(SocialAccount, account_id)
                if account is not None:
                    account.encrypted_tokens = encrypt_json(settings, tokens)
                    account.token_expires_at = utcnow() + timedelta(seconds=refreshed.expires_in or 86400)
                    account.connection_status = "connected"

        try:
            result = await client.publish_video(
                access_token,
                clip_path,
                title=caption or "Stream highlight",
                privacy_level=settings.tiktok_privacy_level,
                duration_seconds=clip_duration,
            )
        except TikTokAPIError as exc:
            message = str(exc)
            lowered = message.lower()
            if "access_token" in lowered or "scope" in lowered or "unauthorized" in lowered or "401" in lowered:
                with ctx.session() as session:
                    account = session.get(SocialAccount, account_id)
                    if account is not None:
                        account.connection_status = "expired"
                raise PublishingAuthError(
                    f"TikTok отклонил токен доступа. Подключите аккаунт заново. ({message})"
                ) from exc
            raise PublishingError(message) from exc
        return PublishOutcome(
            platform="tiktok",
            external_post_id=result.publish_id,
            external_url=result.external_url,
        )
    finally:
        await client.close()


async def _publish_instagram(
    ctx: AppContext,
    tokens: dict,
    ig_user_id: str,
    clip_path,
    clip_id: int,
    caption: str,
) -> PublishOutcome:
    settings = ctx.settings
    base_url = settings.instagram_public_media_base_url
    if not base_url:
        raise PublishingError(
            "Для публикации Reels нужен публичный HTTPS-адрес сервера. Укажите "
            "INSTAGRAM_PUBLIC_MEDIA_BASE_URL (например, адрес туннеля или домена, который "
            "ведёт на этот сервер) и перезапустите бота. Instagram должен иметь возможность "
            "скачать видео по ссылке."
        )
    access_token = str(tokens.get("access_token") or tokens.get("page_access_token") or "")
    if not access_token:
        raise PublishingAuthError("В сохранённых данных Instagram нет токена. Подключите аккаунт заново.")

    exports_dir = settings.storage_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    export_name = f"clip_{clip_id}.mp4"
    export_path = exports_dir / export_name
    try:
        if export_path.exists():
            if export_path.stat().st_size != clip_path.stat().st_size:
                shutil.copyfile(clip_path, export_path)
        else:
            shutil.copyfile(clip_path, export_path)
    except OSError as exc:
        raise PublishingError(f"Не удалось подготовить файл для Instagram: {exc}") from exc

    video_url = f"{base_url.rstrip('/')}/media/{export_name}"
    client = _instagram_client(settings)
    try:
        try:
            result = await client.publish_reel(
                access_token,
                ig_user_id,
                video_url=video_url,
                caption=caption,
            )
        except InstagramAPIError as exc:
            message = str(exc)
            lowered = message.lower()
            if "access token" in lowered or "токен" in lowered or "session" in lowered or "oauth" in lowered:
                with ctx.session() as session:
                    account = session.scalar(
                        select(SocialAccount).where(SocialAccount.platform == "instagram")
                    )
                    if account is not None:
                        account.connection_status = "expired"
                raise PublishingAuthError(
                    f"Instagram отклонил токен доступа. Подключите аккаунт заново. ({message})"
                ) from exc
            raise PublishingError(message) from exc
        return PublishOutcome(
            platform="instagram",
            external_post_id=result.media_id,
            external_url=result.external_url,
        )
    finally:
        await client.close()
