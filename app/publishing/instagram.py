"""Клиент официального Instagram Graph API (Facebook Login + Reels Publishing).

Документация:
  https://developers.facebook.com/docs/instagram-platform/instagram-api-with-facebook-login
  https://developers.facebook.com/docs/video-api/guides/reels-publishing

Публикация Reels требует публичного HTTPS-адреса видео (video_url), поэтому
сервер отдаёт готовый файл из storage/exports через INSTAGRAM_PUBLIC_MEDIA_BASE_URL.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import aiohttp

logger = logging.getLogger(__name__)

INSTAGRAM_SCOPES = (
    "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement,business_management"
)
DEFAULT_POLL_ATTEMPTS = 60
DEFAULT_POLL_INTERVAL = 2.0


class InstagramAPIError(RuntimeError):
    """Ошибка Instagram Graph API без раскрытия токенов."""


@dataclass(frozen=True)
class InstagramAccount:
    ig_user_id: str
    username: str | None
    page_id: str | None
    page_access_token: str
    user_access_token: str
    expires_in: int | None


@dataclass(frozen=True)
class InstagramPublishResult:
    media_id: str
    external_url: str | None = None


def _extract_error(payload: Any, status: int) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
            code = error.get("code")
            subcode = error.get("error_subcode")
            details = f"код {code}" if code is not None else ""
            if subcode is not None:
                details += f"/{subcode}"
            if details and message:
                return f"{message} ({details})"[:400]
            if message:
                return message[:400]
        if payload.get("error_description"):
            return str(payload["error_description"])[:400]
    return f"HTTP {status}"


class InstagramClient:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        api_base_url: str = "https://graph.facebook.com",
        oauth_base_url: str = "https://www.facebook.com",
        api_version: str = "v21.0",
        redirect_uri: str = "http://localhost:8080/instagram/callback",
        session: aiohttp.ClientSession | None = None,
        timeout: float = 60.0,
        poll_attempts: int = DEFAULT_POLL_ATTEMPTS,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self.app_id = app_id
        self._app_secret = app_secret
        self.api_base_url = api_base_url.rstrip("/")
        self.oauth_base_url = oauth_base_url.rstrip("/")
        self.api_version = api_version
        self.redirect_uri = redirect_uri
        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self.poll_attempts = poll_attempts
        self.poll_interval = poll_interval

    async def close(self) -> None:
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
            self._owns_session = True
        return self._session

    def build_authorize_url(self, state: str) -> str:
        params = {
            "client_id": self.app_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": INSTAGRAM_SCOPES,
            "state": state,
        }
        return f"{self.oauth_base_url}/{self.api_version}/dialog/oauth?{urlencode(params)}"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        context: str = "запрос",
    ) -> dict[str, Any]:
        session = self._get_session()
        try:
            async with session.request(method, url, params=params, data=data) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise InstagramAPIError(
                f"Не удалось выполнить {context} в Instagram: {type(exc).__name__}"
            ) from exc
        if not isinstance(payload, dict):
            raise InstagramAPIError(f"Instagram вернул неожиданный ответ (HTTP {response.status})")
        if response.status >= 400 or isinstance(payload.get("error"), dict):
            raise InstagramAPIError(
                f"Ошибка Instagram при запросе «{context}»: {_extract_error(payload, response.status)}"
            )
        return payload

    async def exchange_code(self, code: str) -> InstagramAccount:
        """Обменивает code на длительный токен и находит подключённый Instagram-аккаунт."""
        token_payload = await self._request(
            "GET",
            f"{self.api_base_url}/{self.api_version}/oauth/access_token",
            params={
                "client_id": self.app_id,
                "client_secret": self._app_secret,
                "redirect_uri": self.redirect_uri,
                "code": code,
            },
            context="обмен кода авторизации",
        )
        short_token = token_payload.get("access_token")
        if not short_token:
            raise InstagramAPIError("Instagram не выдал access_token.")

        long_payload = await self._request(
            "GET",
            f"{self.api_base_url}/{self.api_version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": self.app_id,
                "client_secret": self._app_secret,
                "fb_exchange_token": str(short_token),
            },
            context="получение длительного токена",
        )
        user_token = str(long_payload.get("access_token") or short_token)
        try:
            expires_in = int(long_payload.get("expires_in")) if long_payload.get("expires_in") else None
        except (TypeError, ValueError):
            expires_in = None

        pages_payload = await self._request(
            "GET",
            f"{self.api_base_url}/{self.api_version}/me/accounts",
            params={
                "access_token": user_token,
                "fields": "id,name,access_token,instagram_business_account{id,username}",
            },
            context="поиск Instagram-аккаунта",
        )
        for page in pages_payload.get("data") or []:
            if not isinstance(page, dict):
                continue
            instagram = page.get("instagram_business_account")
            if not isinstance(instagram, dict) or not instagram.get("id"):
                continue
            page_token = page.get("access_token") or user_token
            return InstagramAccount(
                ig_user_id=str(instagram["id"]),
                username=str(instagram.get("username")) if instagram.get("username") else None,
                page_id=str(page.get("id")) if page.get("id") else None,
                page_access_token=str(page_token),
                user_access_token=user_token,
                expires_in=expires_in,
            )
        raise InstagramAPIError(
            "Среди ваших страниц Facebook не найдено подключённого профессионального "
            "аккаунта Instagram. Привяжите Instagram к странице Facebook и повторите подключение."
        )

    async def publish_reel(
        self,
        access_token: str,
        ig_user_id: str,
        *,
        video_url: str,
        caption: str,
    ) -> InstagramPublishResult:
        """Создаёт контейнер Reels, дожидается обработки и публикует."""
        base = f"{self.api_base_url}/{self.api_version}"
        created = await self._request(
            "POST",
            f"{base}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption,
                "share_to_feed": "true",
                "access_token": access_token,
            },
            context="создание Reels",
        )
        container_id = created.get("id")
        if not container_id:
            raise InstagramAPIError("Instagram не вернул идентификатор контейнера Reels.")

        last_status = ""
        for attempt in range(self.poll_attempts):
            status_payload = await self._request(
                "GET",
                f"{base}/{container_id}",
                params={"fields": "status_code,status", "access_token": access_token},
                context="проверка готовности Reels",
            )
            last_status = str(status_payload.get("status_code") or "").upper()
            if last_status == "FINISHED":
                break
            if last_status in ("ERROR", "EXPIRED"):
                detail = str(status_payload.get("status") or last_status)
                raise InstagramAPIError(f"Instagram не смог обработать видео: {detail}")
            if attempt + 1 < self.poll_attempts:
                await asyncio.sleep(self.poll_interval)
        else:
            raise InstagramAPIError(
                "Instagram не успел обработать видео за отведённое время "
                f"(статус: {last_status or 'неизвестен'})."
            )

        published = await self._request(
            "POST",
            f"{base}/{ig_user_id}/media_publish",
            data={"creation_id": str(container_id), "access_token": access_token},
            context="публикация Reels",
        )
        media_id = published.get("id")
        if not media_id:
            raise InstagramAPIError("Instagram не подтвердил публикацию (нет id медиа).")

        permalink: str | None = None
        try:
            extra = await self._request(
                "GET",
                f"{base}/{media_id}",
                params={"fields": "permalink", "access_token": access_token},
                context="получение ссылки на публикацию",
            )
            if extra.get("permalink"):
                permalink = str(extra["permalink"])
        except InstagramAPIError:
            logger.info("Instagram не вернул permalink для media_id=%s", media_id)
        return InstagramPublishResult(media_id=str(media_id), external_url=permalink)
