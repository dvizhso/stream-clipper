"""Оркестрация публикации нарезки в TikTok, Instagram или YouTube Shorts.

Публикация запускается только по подтверждённой записи Publication со статусом
pending (её создаёт владелец кнопкой «Подтвердить публикацию»). Успех фиксируется
только после подтверждения со стороны API платформы.

Каждая запись Publication привязана к конкретному аккаунту (account_id):
владелец может подключить несколько аккаунтов одной платформы, переключать
активный аккаунт и публиковать нарезку в каждый из них.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.context import AppContext
from app.metadata.captions import build_caption
from app.models import Clip, ClipMetadata, Publication, SocialAccount
from app.models.base import utcnow
from app.publishing.instagram import InstagramAPIError, InstagramClient
from app.publishing.tiktok import TikTokAPIError, TikTokClient
from app.publishing.tokens import TokenCryptoError, decrypt_json, encrypt_json
from app.publishing.youtube import (
    YouTubeAPIError,
    YouTubeClient,
    build_short_description,
    build_short_tags,
    build_short_title,
)
from app.services.account_service import (
    PLATFORM_NAMES,
    ensure_active_account,
    get_account as resolve_account,
)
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
    note: str | None = None


def _caption_limit(platform: str) -> int:
    if platform == "tiktok":
        return 150
    if platform == "youtube":
        return 5000
    return 2200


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


def _youtube_client(settings) -> YouTubeClient:
    if not settings.youtube_configured:
        raise PublishingAuthError(
            "YouTube не настроен: заполните YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET и "
            "YOUTUBE_REDIRECT_URI в .env."
        )
    return YouTubeClient(
        settings.youtube_client_id or "",
        settings.youtube_client_secret.get_secret_value() if settings.youtube_client_secret else "",
        api_base_url=settings.youtube_api_base_url,
        oauth_base_url=settings.youtube_oauth_base_url or "https://oauth2.googleapis.com",
        redirect_uri=settings.youtube_redirect_uri or "",
    )


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite возвращает даты без часового пояса — приводим к UTC для сравнений."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _load_account(session, platform: str, account_id: int | None = None) -> SocialAccount:
    label = PLATFORM_NAMES.get(platform, platform)
    account = resolve_account(session, platform, account_id)
    if account is None:
        if account_id is not None:
            raise PublishingAuthError(
                f"Аккаунт {label}, в который была поставлена публикация, не найден или отключён. "
                "Выберите аккаунт в «📤 Публикации» и подтвердите публикацию заново."
            )
        raise PublishingAuthError(
            f"Аккаунт {label} не подключён. Откройте «📤 Публикации» и подключите его."
        )
    name = account.account_name or label
    if account.connection_status == "expired":
        raise PublishingAuthError(
            f"Срок действия токена {label} (аккаунт {name}) истёк. Подключите аккаунт заново "
            "в разделе «📤 Публикации»."
        )
    if account.connection_status != "connected":
        raise PublishingAuthError(
            f"Аккаунт {label} ({name}) не подключён. Подключите его в разделе «📤 Публикации»."
        )
    if not account.encrypted_tokens:
        raise PublishingAuthError(
            f"Для аккаунта {label} ({name}) нет сохранённых токенов. Подключите его заново."
        )
    return account


def _mark_account_expired(ctx: AppContext, account_id: int) -> None:
    """Помечает аккаунт как требующий переподключения и выбирает другой активный."""
    with ctx.session() as session:
        account = session.get(SocialAccount, account_id)
        if account is None:
            return
        account.connection_status = "expired"
        ensure_active_account(session, account.platform)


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
        account = _load_account(session, platform, publication.account_id)
        try:
            tokens = decrypt_json(settings, account.encrypted_tokens or "")
        except TokenCryptoError as exc:
            raise PublishingAuthError(str(exc)) from exc
        values = get_all_settings(session)
        if platform == "tiktok" and not values["tiktok_publishing_enabled"]:
            raise PublishingError("Публикация в TikTok отключена в настройках.")
        if platform == "instagram" and not values["instagram_publishing_enabled"]:
            raise PublishingError("Публикация в Instagram отключена в настройках.")
        if platform == "youtube" and not values.get("youtube_publishing_enabled", False):
            raise PublishingError("Публикация в YouTube Shorts отключена в настройках.")
        caption = _caption_for(session, clip.id, limit=_caption_limit(platform))
        meta_row = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip.id))
        title_hint = meta_row.title if meta_row is not None else None
        hashtags = list(meta_row.hashtags or []) if meta_row is not None else []
        clip_duration = clip.duration
        clip_id = clip.id
        account_id = account.id
        account_name = account.account_name
        ig_user_id = account.external_account_id
        expires_at = _as_utc(account.token_expires_at)
        now = utcnow()
        # Старые записи без привязки к аккаунту привязываем к текущему активному,
        # чтобы история публикаций знала, куда ушло видео.
        if publication.account_id != account.id:
            publication.account_id = account.id
        if not publication.account_name:
            publication.account_name = account_name
        session.flush()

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
        outcome = await _publish_instagram(
            ctx, account_id, tokens, ig_user_id, clip_path, clip_id, caption
        )
    elif platform == "youtube":
        outcome = await _publish_youtube(
            ctx,
            account_id,
            tokens,
            clip_path,
            title=build_short_title(title_hint, caption),
            description=build_short_description(caption, hashtags),
            tags=build_short_tags(hashtags),
            expires_at=expires_at,
            now=now,
        )
    else:
        raise PublishingError("Неизвестная платформа публикации.")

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
                _mark_account_expired(ctx, account_id)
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
    account_id: int,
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
                _mark_account_expired(ctx, account_id)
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


async def _publish_youtube(
    ctx: AppContext,
    account_id: int,
    tokens: dict,
    clip_path,
    *,
    title: str,
    description: str,
    tags: list[str],
    expires_at: datetime | None,
    now: datetime,
) -> PublishOutcome:
    settings = ctx.settings
    access_token = str(tokens.get("access_token") or "")
    refresh_token = tokens.get("refresh_token")
    if not access_token and not refresh_token:
        raise PublishingAuthError("В сохранённых данных YouTube нет токена. Подключите аккаунт заново.")
    client = _youtube_client(settings)
    try:
        # Google выдаёт короткоживущий access_token (обычно на 1 час), поэтому
        # обновляем его заранее через refresh_token.
        needs_refresh = bool(refresh_token) and (
            not access_token or expires_at is None or expires_at <= now + timedelta(minutes=5)
        )
        if needs_refresh:
            try:
                refreshed = await client.refresh_tokens(str(refresh_token))
            except YouTubeAPIError as exc:
                message = str(exc)
                lowered = message.lower()
                if any(
                    marker in lowered
                    for marker in ("invalid_grant", "revoked", "400", "401", "invalid_request")
                ):
                    _mark_account_expired(ctx, account_id)
                    raise PublishingAuthError(
                        "Не удалось обновить токен YouTube: доступ отозван или истёк. "
                        f"Подключите аккаунт заново. ({message})"
                    ) from exc
                raise PublishingError(f"Не удалось обновить токен YouTube: {message}") from exc
            access_token = refreshed.access_token
            tokens = {
                **tokens,
                "access_token": refreshed.access_token,
                "refresh_token": refreshed.refresh_token or refresh_token,
                "scope": refreshed.scope or tokens.get("scope"),
            }
            with ctx.session() as session:
                account = session.get(SocialAccount, account_id)
                if account is not None:
                    account.encrypted_tokens = encrypt_json(settings, tokens)
                    account.token_expires_at = utcnow() + timedelta(
                        seconds=max(60, refreshed.expires_in or 3600)
                    )
                    account.connection_status = "connected"
        if not access_token:
            raise PublishingAuthError("В сохранённых данных YouTube нет access_token. Подключите аккаунт заново.")

        try:
            result = await client.upload_short(
                access_token,
                clip_path,
                title=title,
                description=description,
                tags=tags,
                privacy_status=settings.youtube_privacy_status,
                category_id=settings.youtube_category_id,
            )
        except YouTubeAPIError as exc:
            message = str(exc)
            lowered = message.lower()
            if any(
                marker in lowered
                for marker in (
                    "401",
                    "unauthorized",
                    "invalid credentials",
                    "invalid_grant",
                    "access token",
                    "access_token",
                )
            ):
                _mark_account_expired(ctx, account_id)
                raise PublishingAuthError(
                    f"YouTube отклонил токен доступа. Подключите аккаунт заново. ({message})"
                ) from exc
            raise PublishingError(message) from exc
        return PublishOutcome(
            platform="youtube",
            external_post_id=result.video_id,
            external_url=result.external_url,
            note=result.note,
        )
    finally:
        await client.close()
