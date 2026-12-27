"""Клиент официального YouTube Data API v3: OAuth и загрузка Shorts.

Документация:
  https://developers.google.com/youtube/v3/guides/uploading_a_video
  https://developers.google.com/youtube/v3/docs/videos/insert
  https://developers.google.com/identity/protocols/oauth2/web-server

Публикация считается успешной только после того, как YouTube вернул ID видео.
Загрузка идёт через resumable upload: сначала создаётся сессия загрузки, затем
файл отправляется одним PUT-запросом (короткие ролики обычно меньше 100 МБ).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import aiohttp

from app.metadata.captions import build_caption, normalize_hashtags

logger = logging.getLogger(__name__)

YOUTUBE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_SCOPES = "https://www.googleapis.com/auth/youtube.upload openid email profile"
YOUTUBE_DEFAULT_CATEGORY_ID = "22"
SHORTS_TITLE_LIMIT = 100
SHORTS_DESCRIPTION_LIMIT = 5000
SHORTS_HASHTAG = "#Shorts"

_ANGLE_BRACKETS_RE = re.compile(r"[<>]")
_SPACES_RE = re.compile(r"\s+")


class YouTubeAPIError(RuntimeError):
    """Ошибка YouTube API без раскрытия токенов в тексте."""


@dataclass(frozen=True)
class YouTubeTokens:
    access_token: str
    refresh_token: str | None
    expires_in: int
    scope: str | None = None
    token_type: str | None = None


@dataclass(frozen=True)
class YouTubeAccountInfo:
    external_id: str | None = None
    channel_id: str | None = None
    channel_title: str | None = None
    email: str | None = None
    name: str | None = None
    google_sub: str | None = None

    @property
    def display_name(self) -> str | None:
        return self.channel_title or self.email or self.name or None


@dataclass(frozen=True)
class YouTubePublishResult:
    video_id: str
    external_url: str
    privacy_status: str
    note: str | None = None


def _extract_error(payload: Any, status: int) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
            reason = ""
            errors = error.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                reason = str(errors[0].get("reason") or "")
            if message and reason:
                return f"{message} ({reason})"[:400]
            if message:
                return message[:400]
            if error.get("status"):
                return str(error["status"])[:400]
        if isinstance(error, str) and error:
            description = payload.get("error_description") or payload.get("message") or ""
            return f"{error}: {description}".strip(": ")[:400]
    return f"HTTP {status}"


def clean_youtube_text(value: str) -> str:
    """Убирает символы < и >, которые YouTube не принимает в названии и описании."""
    return _ANGLE_BRACKETS_RE.sub("", value or "")


def build_short_title(title: str | None, caption: str, *, limit: int = SHORTS_TITLE_LIMIT) -> str:
    """Название ролика YouTube (≤ 100 символов) с меткой #Shorts."""
    suffix = " #Shorts"
    base = _SPACES_RE.sub(" ", clean_youtube_text(title or "")).strip(" -—|:")
    if not base:
        first_line = next(
            (line.strip() for line in (caption or "").splitlines() if line.strip()), ""
        )
        base = _SPACES_RE.sub(" ", clean_youtube_text(first_line)).strip()
    if not base:
        base = "Stream highlight"
    available = max(10, limit - len(suffix))
    if len(base) > available:
        base = base[: available - 1].rstrip() + "…"
    if "shorts" in base.lower():
        return base[:limit]
    return f"{base}{suffix}"[:limit]


def build_short_description(
    description: str | None,
    hashtags: list[str] | None,
    *,
    limit: int = SHORTS_DESCRIPTION_LIMIT,
) -> str:
    """Описание ролика YouTube: подпись с хэштегами и обязательной меткой #Shorts."""
    raw = build_caption(
        clean_youtube_text(description or ""), list(hashtags or []), limit=limit
    ).strip()
    if "#shorts" not in raw.lower():
        suffix = f"\n\n{SHORTS_HASHTAG}"
        available = limit - len(suffix)
        if len(raw) > available:
            raw = raw[:available].rstrip()
        raw = f"{raw}{suffix}" if raw else SHORTS_HASHTAG
    return raw[:limit].strip()


def build_short_tags(hashtags: list[str] | None) -> list[str]:
    """Теги ролика YouTube из хэштегов нарезки (с меткой shorts)."""
    tags = normalize_hashtags(hashtags or [])
    if "shorts" not in [tag.lower() for tag in tags]:
        tags.append("shorts")
    return tags[:12]


class YouTubeClient:
    """Асинхронный клиент OAuth и загрузки Shorts через YouTube Data API v3."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        api_base_url: str = "https://www.googleapis.com",
        oauth_base_url: str = "https://oauth2.googleapis.com",
        redirect_uri: str = "http://localhost:8080/youtube/callback",
        session: aiohttp.ClientSession | None = None,
        timeout: float = 600.0,
    ) -> None:
        self.client_id = client_id
        self._client_secret = client_secret
        self.api_base_url = api_base_url.rstrip("/")
        self.oauth_base_url = oauth_base_url.rstrip("/")
        self.redirect_uri = redirect_uri
        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=timeout)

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
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": YOUTUBE_SCOPES,
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
        return f"{YOUTUBE_AUTHORIZE_URL}?{urlencode(params)}"

    async def _token_request(self, data: dict[str, str]) -> YouTubeTokens:
        session = self._get_session()
        try:
            async with session.post(
                f"{self.oauth_base_url}/token",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise YouTubeAPIError(
                f"Не удалось подключиться к Google: {type(exc).__name__}"
            ) from exc
        if not isinstance(payload, dict) or response.status != 200 or not payload.get("access_token"):
            raise YouTubeAPIError(
                f"Google отклонил авторизацию: {_extract_error(payload, response.status)}"
            )
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        return YouTubeTokens(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]) if payload.get("refresh_token") else None,
            expires_in=expires_in,
            scope=payload.get("scope"),
            token_type=payload.get("token_type"),
        )

    async def exchange_code(self, code: str) -> YouTubeTokens:
        return await self._token_request(
            {
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self.redirect_uri,
            }
        )

    async def refresh_tokens(self, refresh_token: str) -> YouTubeTokens:
        return await self._token_request(
            {
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            }
        )

    async def _get_json(
        self,
        url: str,
        access_token: str,
        *,
        params: dict[str, str] | None = None,
        context: str = "запрос",
    ) -> dict[str, Any]:
        session = self._get_session()
        try:
            async with session.get(
                url, params=params, headers={"Authorization": f"Bearer {access_token}"}
            ) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise YouTubeAPIError(
                f"Не удалось выполнить {context} в YouTube: {type(exc).__name__}"
            ) from exc
        if not isinstance(payload, dict):
            raise YouTubeAPIError(f"YouTube вернул неожиданный ответ (HTTP {response.status})")
        if response.status >= 400:
            raise YouTubeAPIError(
                f"YouTube API (HTTP {response.status}): {_extract_error(payload, response.status)}"
            )
        return payload

    async def get_account_info(self, access_token: str) -> YouTubeAccountInfo:
        """Необязательные данные аккаунта для отображения имени в боте.

        Название канала и e-mail запрашиваются по возможности: если приложение
        не имеет доступа к одному из методов, подключение всё равно продолжится.
        """
        google_sub = email = name = None
        try:
            userinfo = await self._get_json(
                f"{self.api_base_url}/oauth2/v3/userinfo",
                access_token,
                context="получение данных Google-аккаунта",
            )
            google_sub = str(userinfo["sub"]) if userinfo.get("sub") else None
            email = str(userinfo["email"]) if userinfo.get("email") else None
            name = str(userinfo["name"]) if userinfo.get("name") else None
        except YouTubeAPIError:
            logger.info("Данные Google-аккаунта (userinfo) недоступны")

        channel_id = channel_title = None
        try:
            payload = await self._get_json(
                f"{self.api_base_url}/youtube/v3/channels",
                access_token,
                params={"part": "snippet", "mine": "true"},
                context="получение канала YouTube",
            )
            items = payload.get("items")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                if items[0].get("id"):
                    channel_id = str(items[0]["id"])
                snippet = items[0].get("snippet")
                if isinstance(snippet, dict) and snippet.get("title"):
                    channel_title = str(snippet["title"])
        except YouTubeAPIError:
            logger.info("Название канала YouTube недоступно — используется имя Google-аккаунта")

        return YouTubeAccountInfo(
            external_id=channel_id or google_sub or email,
            channel_id=channel_id,
            channel_title=channel_title,
            email=email,
            name=name,
            google_sub=google_sub,
        )

    async def upload_short(
        self,
        access_token: str,
        file_path: Path,
        *,
        title: str,
        description: str,
        tags: list[str] | None = None,
        privacy_status: str = "private",
        category_id: str = YOUTUBE_DEFAULT_CATEGORY_ID,
    ) -> YouTubePublishResult:
        """Загружает вертикальный ролик на YouTube и возвращает ID видео."""
        if not file_path.is_file():
            raise YouTubeAPIError("Файл видео не найден.")
        size = file_path.stat().st_size
        if size <= 0:
            raise YouTubeAPIError("Файл видео пустой.")

        session = self._get_session()
        metadata = {
            "snippet": {
                "title": title[:SHORTS_TITLE_LIMIT],
                "description": description[:SHORTS_DESCRIPTION_LIMIT],
                "tags": list(tags or []),
                "categoryId": str(category_id or YOUTUBE_DEFAULT_CATEGORY_ID),
            },
            "status": {
                "privacyStatus": privacy_status,
                "selfDeclaredMadeForKids": False,
            },
        }
        init_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": "video/mp4",
        }
        init_url = f"{self.api_base_url}/upload/youtube/v3/videos"
        try:
            async with session.post(
                init_url,
                params={"uploadType": "resumable", "part": "snippet,status"},
                json=metadata,
                headers=init_headers,
            ) as response:
                init_status = response.status
                init_text = await response.text()
                location = response.headers.get("Location")
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise YouTubeAPIError(f"Не удалось подключиться к YouTube: {type(exc).__name__}") from exc
        if init_status not in (200, 201) or not location:
            try:
                payload = json.loads(init_text) if init_text else None
            except ValueError:
                payload = None
            message = (
                _extract_error(payload, init_status)
                if isinstance(payload, dict)
                else (init_text[:200] or f"HTTP {init_status}")
            )
            raise YouTubeAPIError(
                f"YouTube не принял запрос на загрузку (HTTP {init_status}): {message}"
            )

        upload_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "video/mp4",
            "Content-Length": str(size),
        }
        try:
            with file_path.open("rb") as handle:
                async with session.put(location, data=handle, headers=upload_headers) as response:
                    upload_status = response.status
                    upload_text = await response.text()
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise YouTubeAPIError(f"Ошибка загрузки видео на YouTube: {type(exc).__name__}") from exc

        try:
            payload = json.loads(upload_text) if upload_text else {}
        except ValueError:
            payload = {}
        if upload_status not in (200, 201) or not isinstance(payload, dict) or not payload.get("id"):
            message = (
                _extract_error(payload, upload_status)
                if isinstance(payload, dict) and payload
                else (upload_text[:200] or f"HTTP {upload_status}")
            )
            raise YouTubeAPIError(f"YouTube не принял видео (HTTP {upload_status}): {message}")

        video_id = str(payload["id"])
        returned_privacy = ""
        status_block = payload.get("status")
        if isinstance(status_block, dict):
            returned_privacy = str(status_block.get("privacyStatus") or "")
        note = None
        if returned_privacy and returned_privacy != privacy_status:
            note = (
                f"YouTube сохранил видео с приватностью «{returned_privacy}» вместо запрошенной "
                f"«{privacy_status}» (ограничение неаудированного API-приложения или канала). "
                "Проверьте видео в YouTube Studio и при необходимости опубликуйте его вручную."
            )
        return YouTubePublishResult(
            video_id=video_id,
            external_url=f"https://www.youtube.com/shorts/{video_id}",
            privacy_status=returned_privacy or privacy_status,
            note=note,
        )
