"""Официальный Twitch API (Helix): пользователи, архивные VOD и клипы.

Клиент использует app access token (client credentials). Он не скачивает
видео и не обходит ограничения Twitch: API не выдаёт прямых ссылок на файлы
VOD/клипов, поэтому найденные материалы сохраняются как метаданные, а для
обработки владелец загружает разрешённый файл сам.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

_DURATION_RE = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?")


class TwitchError(RuntimeError):
    """Ошибка Twitch API с понятным русским текстом (без секретов)."""


def parse_twitch_duration(value: str | None) -> float:
    """«1h2m3s» / «45s» → секунды."""
    if not value:
        return 0.0
    match = _DURATION_RE.fullmatch(str(value).strip())
    if not match:
        return 0.0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = float(match.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


class TwitchClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        base_url: str = "https://api.twitch.tv",
        session: aiohttp.ClientSession | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._base_url = base_url.rstrip("/")
        self._session = session
        self._owns_session = session is None
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._token: str | None = None
        self._token_expires_at = 0.0

    async def __aenter__(self) -> "TwitchClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _fetch_token(self) -> str:
        session = self._get_session()
        try:
            async with session.post(
                f"{self._base_url}/oauth2/token",
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "grant_type": "client_credentials",
                },
            ) as response:
                payload = await response.json(content_type=None)
                if response.status != 200 or "access_token" not in payload:
                    message = str(payload.get("message") or "проверьте Client ID и Client Secret")[:200]
                    raise TwitchError(f"Twitch не выдал токен (HTTP {response.status}): {message}")
                self._token = str(payload["access_token"])
                expires_in = float(payload.get("expires_in") or 3600)
                self._token_expires_at = time.monotonic() + max(60.0, expires_in - 120.0)
                return self._token
        except TwitchError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise TwitchError(f"Не удалось подключиться к Twitch API: {type(exc).__name__}") from exc

    async def _ensure_token(self, *, force: bool = False) -> str:
        if force or not self._token or time.monotonic() >= self._token_expires_at:
            return await self._fetch_token()
        return self._token

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        session = self._get_session()
        for attempt in range(2):
            token = await self._ensure_token(force=attempt == 1)
            headers = {"Client-Id": self._client_id, "Authorization": f"Bearer {token}"}
            try:
                async with session.get(f"{self._base_url}{path}", params=params, headers=headers) as response:
                    if response.status == 401 and attempt == 0:
                        continue
                    payload = await response.json(content_type=None)
                    if response.status != 200:
                        message = str(payload.get("message") or "неизвестная ошибка")[:200] if isinstance(payload, dict) else ""
                        raise TwitchError(f"Twitch API вернул HTTP {response.status}: {message}")
                    return payload if isinstance(payload, dict) else {}
            except TwitchError:
                raise
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                raise TwitchError(f"Ошибка запроса к Twitch API: {type(exc).__name__}") from exc
        raise TwitchError("Twitch API отклонил токен. Проверьте Client ID и Client Secret.")

    async def get_user_by_login(self, login: str) -> dict[str, Any] | None:
        payload = await self._get("/helix/users", {"login": login.lower()})
        data = payload.get("data") or []
        if not data:
            return None
        user = data[0]
        return {
            "id": str(user.get("id")),
            "login": str(user.get("login") or login).lower(),
            "display_name": user.get("display_name"),
            "description": user.get("description"),
            "profile_image_url": user.get("profile_image_url"),
        }

    async def get_videos(self, user_id: str, *, first: int = 5) -> list[dict[str, Any]]:
        payload = await self._get(
            "/helix/videos",
            {"user_id": user_id, "type": "archive", "sort": "time", "first": max(1, min(first, 20))},
        )
        result: list[dict[str, Any]] = []
        for item in payload.get("data") or []:
            result.append(
                {
                    "id": str(item.get("id")),
                    "title": str(item.get("title") or "Без названия")[:255],
                    "url": item.get("url"),
                    "created_at": _parse_dt(item.get("created_at") or item.get("published_at")),
                    "duration_seconds": parse_twitch_duration(item.get("duration")) or None,
                    "type": item.get("type") or "archive",
                    "thumbnail_url": item.get("thumbnail_url"),
                }
            )
        return result

    async def get_clips(self, broadcaster_id: str, *, first: int = 10) -> list[dict[str, Any]]:
        payload = await self._get(
            "/helix/clips",
            {"broadcaster_id": broadcaster_id, "first": max(1, min(first, 100))},
        )
        result: list[dict[str, Any]] = []
        for item in payload.get("data") or []:
            duration = item.get("duration")
            try:
                duration_seconds = float(duration) if duration is not None else None
            except (TypeError, ValueError):
                duration_seconds = None
            result.append(
                {
                    "id": str(item.get("id")),
                    "title": str(item.get("title") or "Без названия")[:255],
                    "url": item.get("url"),
                    "created_at": _parse_dt(item.get("created_at")),
                    "duration_seconds": duration_seconds,
                    "thumbnail_url": item.get("thumbnail_url"),
                    "view_count": item.get("view_count"),
                }
            )
        return result
