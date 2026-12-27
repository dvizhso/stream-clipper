"""Клиент официального TikTok Content Posting API.

Документация: https://developers.tiktok.com/doc/content-posting-api-get-started
Публикация считается успешной только после подтверждения статуса PUBLISH_COMPLETE.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import aiohttp

logger = logging.getLogger(__name__)

TIKTOK_SCOPES = "user.info.basic,video.publish"
MAX_SINGLE_CHUNK = 64 * 1024 * 1024
MIN_CHUNK = 5 * 1024 * 1024
DEFAULT_POLL_ATTEMPTS = 60
DEFAULT_POLL_INTERVAL = 2.0


class TikTokAPIError(RuntimeError):
    """Ошибка TikTok API без токенов в тексте."""


@dataclass(frozen=True)
class TikTokTokens:
    access_token: str
    refresh_token: str | None
    open_id: str | None
    expires_in: int
    refresh_expires_in: int | None
    scope: str | None


@dataclass(frozen=True)
class TikTokPublishResult:
    publish_id: str
    status: str
    external_url: str | None = None


def _extract_error(payload: Any, status: int) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
            message = str(error.get("message") or "")
            if code and code != "ok":
                return f"{code}: {message}".strip(": ")[:300]
        if isinstance(error, str) and error:
            description = payload.get("error_description") or payload.get("message") or ""
            return f"{error}: {description}".strip(": ")[:300]
        if payload.get("message"):
            return str(payload["message"])[:300]
    return f"HTTP {status}"


class TikTokClient:
    """Асинхронный клиент OAuth и публикации TikTok."""

    def __init__(
        self,
        client_key: str,
        client_secret: str,
        *,
        api_base_url: str = "https://open.tiktokapis.com",
        auth_base_url: str = "https://www.tiktok.com",
        redirect_uri: str = "http://localhost:8080/tiktok/callback",
        session: aiohttp.ClientSession | None = None,
        timeout: float = 60.0,
        poll_attempts: int = DEFAULT_POLL_ATTEMPTS,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self.client_key = client_key
        self._client_secret = client_secret
        self.api_base_url = api_base_url.rstrip("/")
        self.auth_base_url = auth_base_url.rstrip("/")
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
            "client_key": self.client_key,
            "scope": TIKTOK_SCOPES,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "state": state,
        }
        return f"{self.auth_base_url}/v2/auth/authorize/?" + urlencode(params)

    async def _token_request(self, data: dict[str, str]) -> TikTokTokens:
        session = self._get_session()
        try:
            async with session.post(
                f"{self.api_base_url}/v2/oauth/token/",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise TikTokAPIError(f"Не удалось подключиться к TikTok: {type(exc).__name__}") from exc
        if not isinstance(payload, dict) or response.status != 200 or not payload.get("access_token"):
            raise TikTokAPIError(f"TikTok отклонил авторизацию: {_extract_error(payload, response.status)}")
        return TikTokTokens(
            access_token=str(payload["access_token"]),
            refresh_token=payload.get("refresh_token"),
            open_id=str(payload["open_id"]) if payload.get("open_id") else None,
            expires_in=int(payload.get("expires_in") or 0),
            refresh_expires_in=(
                int(payload["refresh_expires_in"]) if payload.get("refresh_expires_in") else None
            ),
            scope=payload.get("scope"),
        )

    async def exchange_code(self, code: str) -> TikTokTokens:
        return await self._token_request(
            {
                "client_key": self.client_key,
                "client_secret": self._client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self.redirect_uri,
            }
        )

    async def refresh_tokens(self, refresh_token: str) -> TikTokTokens:
        return await self._token_request(
            {
                "client_key": self.client_key,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            }
        )

    async def _api(
        self,
        method: str,
        path: str,
        access_token: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        session = self._get_session()
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            async with session.request(
                method,
                f"{self.api_base_url}{path}",
                headers=headers,
                json=json_body if json_body is not None else None,
                params=params,
            ) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise TikTokAPIError(f"Не удалось подключиться к TikTok: {type(exc).__name__}") from exc
        if not isinstance(payload, dict):
            raise TikTokAPIError(f"TikTok вернул неожиданный ответ (HTTP {response.status})")
        error = payload.get("error")
        error_code = str(error.get("code") or "ok") if isinstance(error, dict) else "ok"
        if response.status >= 400 or error_code not in ("ok", ""):
            raise TikTokAPIError(f"TikTok API: {_extract_error(payload, response.status)}")
        return payload

    async def get_user_info(self, access_token: str) -> dict[str, Any]:
        """Необязательные данные профиля для отображения имени аккаунта в боте."""
        payload = await self._api(
            "GET",
            "/v2/user/info/",
            access_token,
            params={"fields": "open_id,display_name,username"},
        )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    async def get_creator_info(self, access_token: str) -> dict[str, Any]:
        payload = await self._api(
            "POST", "/v2/post/publish/creator_info/query/", access_token, json_body={}
        )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    async def initialize_video_post(
        self,
        access_token: str,
        *,
        title: str,
        video_size: int,
        privacy_level: str,
        chunk_size: int,
        total_chunk_count: int,
    ) -> dict[str, Any]:
        body = {
            "post_info": {
                "title": title,
                "privacy_level": privacy_level,
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": video_size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunk_count,
            },
        }
        payload = await self._api(
            "POST", "/v2/post/publish/video/init/", access_token, json_body=body
        )
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("publish_id") or not data.get("upload_url"):
            raise TikTokAPIError("TikTok не вернул адрес для загрузки видео.")
        return data

    async def upload_video(self, upload_url: str, file_path: Path) -> None:
        """Загружает файл по upload_url частями (single chunk до 64 МБ)."""
        session = self._get_session()
        size = file_path.stat().st_size
        if size <= 0:
            raise TikTokAPIError("Файл видео пустой.")
        if size <= MAX_SINGLE_CHUNK:
            chunk_size = size
            total_chunks = 1
        else:
            total_chunks = int(math.ceil(size / MAX_SINGLE_CHUNK))
            chunk_size = int(math.ceil(size / total_chunks))
            # TikTok требует chunk_size не меньше 5 МБ (последний чанк может быть меньше)
            if chunk_size < MIN_CHUNK:
                chunk_size = MIN_CHUNK
                total_chunks = int(math.ceil(size / chunk_size))
        with file_path.open("rb") as handle:
            for index in range(total_chunks):
                start = index * chunk_size
                handle.seek(start)
                chunk = handle.read(chunk_size)
                if not chunk and index > 0:
                    break
                end = start + len(chunk) - 1
                headers = {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                }
                try:
                    async with session.put(upload_url, data=chunk, headers=headers) as response:
                        if response.status not in (200, 201, 204, 206):
                            text = (await response.text())[:200]
                            raise TikTokAPIError(
                                f"TikTok не принял видео (HTTP {response.status}): {text}"
                            )
                except TikTokAPIError:
                    raise
                except (aiohttp.ClientError, TimeoutError) as exc:
                    raise TikTokAPIError(
                        f"Ошибка загрузки видео в TikTok: {type(exc).__name__}"
                    ) from exc

    async def fetch_status(self, access_token: str, publish_id: str) -> dict[str, Any]:
        payload = await self._api(
            "POST",
            "/v2/post/publish/status/fetch/",
            access_token,
            json_body={"publish_id": publish_id},
        )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    async def publish_video(
        self,
        access_token: str,
        file_path: Path,
        *,
        title: str,
        privacy_level: str,
        allowed_privacy_levels: list[str] | None = None,
        max_duration_seconds: int | None = None,
        duration_seconds: float | None = None,
    ) -> TikTokPublishResult:
        """Публикует видео напрямую и ждёт подтверждения статуса от TikTok."""
        creator = await self.get_creator_info(access_token)
        options = [
            str(level)
            for level in (creator.get("privacy_level_options") or [])
            if isinstance(level, str)
        ]
        effective_privacy = privacy_level
        if options and privacy_level not in options:
            # Запрошенный уровень недоступен (например, для неаудированного приложения).
            # Не повышаем приватность самовольно до публичного — используем самый закрытый.
            if "SELF_ONLY" in options:
                effective_privacy = "SELF_ONLY"
            else:
                raise TikTokAPIError(
                    "TikTok не разрешает выбранный уровень приватности. Доступные: "
                    + ", ".join(options)
                )
        max_duration = creator.get("max_video_post_duration_sec")
        if (
            isinstance(max_duration, (int, float))
            and max_duration > 0
            and duration_seconds is not None
            and duration_seconds > max_duration + 1.0
        ):
            raise TikTokAPIError(
                f"Видео длиннее допустимого для TikTok ({int(max_duration)} сек). "
                "Уменьшите длительность нарезки."
            )

        size = file_path.stat().st_size
        if size <= MAX_SINGLE_CHUNK:
            chunk_size, total_chunks = size, 1
        else:
            total_chunks = int(math.ceil(size / MAX_SINGLE_CHUNK))
            chunk_size = int(math.ceil(size / total_chunks))
            if chunk_size < MIN_CHUNK:
                chunk_size = MIN_CHUNK
                total_chunks = int(math.ceil(size / chunk_size))

        init = await self.initialize_video_post(
            access_token,
            title=title,
            video_size=size,
            privacy_level=effective_privacy,
            chunk_size=chunk_size,
            total_chunk_count=total_chunks,
        )
        publish_id = str(init["publish_id"])
        await self.upload_video(str(init["upload_url"]), file_path)

        last_status = ""
        for attempt in range(self.poll_attempts):
            data = await self.fetch_status(access_token, publish_id)
            last_status = str(data.get("status") or "").upper()
            if last_status == "PUBLISH_COMPLETE":
                return TikTokPublishResult(
                    publish_id=publish_id,
                    status=last_status,
                    external_url=None,
                )
            if last_status == "FAILED":
                reason = str(data.get("fail_reason") or "TikTok не указал причину")
                raise TikTokAPIError(f"TikTok отклонил публикацию: {reason}")
            if last_status == "SEND_TO_USER_INBOX":
                raise TikTokAPIError(
                    "TikTok отправил видео в личные сообщения/черновики аккаунта, "
                    "а не опубликовал его. Откройте приложение TikTok и завершите публикацию вручную."
                )
            if attempt + 1 < self.poll_attempts:
                await asyncio.sleep(self.poll_interval)
        raise TikTokAPIError(
            "TikTok принял видео, но не подтвердил публикацию за отведённое время "
            f"(последний статус: {last_status or 'неизвестен'}). Проверьте аккаунт TikTok вручную, "
            "прежде чем повторять публикацию, чтобы не создать дубль."
        )
