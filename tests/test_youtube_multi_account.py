"""Тесты YouTube Shorts и нескольких аккаунтов на одну платформу.

Все запросы к Google/YouTube идут на локальный фальшивый сервер: реальная сеть,
настоящие токены и публикации не используются. Проверяются OAuth, шифрование
токенов, обновление access_token, загрузка Shorts через YouTube Data API v3,
предупреждение о приватности, ошибки загрузки, переключение активного аккаунта
и выбор конкретного аккаунта для публикации.
"""

from __future__ import annotations

import asyncio
import socket
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest
from aiohttp import web
from cryptography.fernet import Fernet
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.bot import keyboards, texts
from app.context import AppContext
from app.models import Clip, ClipEvent, Publication, SocialAccount
from app.models.base import utcnow
from app.publishing.callback_server import start_callback_server
from app.publishing.publisher import publish_publication
from app.publishing.tokens import decrypt_json, encrypt_json
from app.services import account_service, content_service, oauth_service
from app.services.publication_service import (
    PublicationError,
    get_approved_clip_view,
    process_pending_publications,
    queue_publication,
)
from app.services.settings_service import get_all_settings
from tests.conftest import make_settings, seed_ready_clip
from tests.test_publishing import _enable, _keys, _make_ctx


# ---------------------------------------------------------------------------
# Фальшивый сервер Google OAuth + YouTube Data API v3
# ---------------------------------------------------------------------------


class FakeYouTubeServer:
    """Минимальная имитация OAuth-токенов, userinfo, channels и resumable upload."""

    def __init__(self) -> None:
        self.base_url = ""
        self.accounts: dict[str, dict[str, str]] = {
            "code-first": {
                "access_token": "yt-access",
                "refresh_token": "yt-refresh",
                "sub": "google-1",
                "email": "first@example.com",
                "name": "First User",
                "channel_id": "UC-first",
                "channel_title": "First Channel",
                "token_key": "first",
            },
            "code-second": {
                "access_token": "yt-access-2",
                "refresh_token": "yt-refresh-2",
                "sub": "google-2",
                "email": "second@example.com",
                "name": "Second User",
                "channel_id": "UC-second",
                "channel_title": "Second Channel",
                "token_key": "second",
            },
        }
        self.refresh_map: dict[str, str] = {
            "yt-refresh": "first",
            "yt-refresh-2": "second",
            "revoked-refresh": "revoked",
        }
        self.revoked_refresh_tokens: set[str] = set()
        self.fail_init: tuple[int, dict] | None = None
        self.fail_put: tuple[int, dict] | None = None
        self.privacy_override: str | None = None
        self.token_requests: list[dict] = []
        self.userinfo_requests: list[str] = []
        self.channel_requests: list[str] = []
        self.upload_inits: list[dict] = []
        self.upload_puts: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self._session_counter = 0
        self._app = web.Application()
        self._app.router.add_post("/token", self._token)
        self._app.router.add_get("/oauth2/v3/userinfo", self._userinfo)
        self._app.router.add_get("/youtube/v3/channels", self._channels)
        self._app.router.add_post("/upload/youtube/v3/videos", self._upload_init)
        self._app.router.add_put("/upload-session/{sid}", self._upload_put)
        self._runner: web.AppRunner | None = None

    async def start(self) -> str:
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.base_url = f"http://127.0.0.1:{port}"
        return self.base_url

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    @staticmethod
    def _bearer(request: web.Request) -> str:
        header = request.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            return header[len("Bearer ") :]
        return ""

    def _account_by_token(self, token: str) -> dict | None:
        if token in ("yt-access", "yt-access-refreshed"):
            token_key = "first"
        elif token in ("yt-access-2", "yt-access-2-refreshed"):
            token_key = "second"
        else:
            return None
        for account in self.accounts.values():
            if account["token_key"] == token_key:
                return account
        return None

    async def _token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.token_requests.append(form)
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            account = self.accounts.get(form.get("code") or "")
            if account is None:
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "Bad code"}, status=400
                )
            return web.json_response(
                {
                    "access_token": account["access_token"],
                    "refresh_token": account["refresh_token"],
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/youtube.upload openid email profile",
                    "token_type": "Bearer",
                }
            )
        if grant_type == "refresh_token":
            refresh_token = form.get("refresh_token") or ""
            if refresh_token in self.revoked_refresh_tokens or refresh_token not in self.refresh_map:
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
                    status=400,
                )
            token_key = self.refresh_map[refresh_token]
            if token_key == "revoked":
                return web.json_response(
                    {"error": "invalid_grant", "error_description": "Token has been expired or revoked."},
                    status=400,
                )
            new_token = "yt-access-refreshed" if token_key == "first" else "yt-access-2-refreshed"
            return web.json_response(
                {
                    "access_token": new_token,
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/youtube.upload",
                    "token_type": "Bearer",
                }
            )
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    async def _userinfo(self, request: web.Request) -> web.Response:
        token = self._bearer(request)
        self.userinfo_requests.append(token)
        account = self._account_by_token(token)
        if account is None:
            return web.json_response({"error": {"message": "Invalid Credentials"}}, status=401)
        return web.json_response(
            {"sub": account["sub"], "email": account["email"], "name": account["name"]}
        )

    async def _channels(self, request: web.Request) -> web.Response:
        token = self._bearer(request)
        self.channel_requests.append(token)
        account = self._account_by_token(token)
        if account is None:
            return web.json_response({"error": {"message": "Invalid Credentials"}}, status=401)
        return web.json_response(
            {
                "items": [
                    {
                        "id": account["channel_id"],
                        "snippet": {"title": account["channel_title"]},
                    }
                ]
            }
        )

    async def _upload_init(self, request: web.Request) -> web.Response:
        token = self._bearer(request)
        metadata = await request.json()
        self.upload_inits.append(
            {
                "token": token,
                "metadata": metadata,
                "query": dict(request.query),
                "content_type": request.headers.get("Content-Type"),
                "content_length": request.headers.get("X-Upload-Content-Length"),
                "upload_type": request.headers.get("X-Upload-Content-Type"),
            }
        )
        if self._account_by_token(token) is None:
            return web.json_response(
                {
                    "error": {
                        "code": 401,
                        "message": "Invalid Credentials",
                        "errors": [{"reason": "authError"}],
                    }
                },
                status=401,
            )
        if self.fail_init is not None:
            status, payload = self.fail_init
            return web.json_response(payload, status=status)
        self._session_counter += 1
        sid = f"s{self._session_counter}"
        self.sessions[sid] = metadata
        return web.Response(status=200, headers={"Location": f"{self.base_url}/upload-session/{sid}"})

    async def _upload_put(self, request: web.Request) -> web.Response:
        token = self._bearer(request)
        sid = request.match_info["sid"]
        body = await request.read()
        self.upload_puts.append(
            {
                "sid": sid,
                "token": token,
                "bytes": body,
                "content_type": request.headers.get("Content-Type"),
                "content_length": request.headers.get("Content-Length"),
            }
        )
        if self._account_by_token(token) is None:
            return web.json_response({"error": {"code": 401, "message": "Invalid Credentials"}}, status=401)
        if self.fail_put is not None:
            status, payload = self.fail_put
            return web.json_response(payload, status=status)
        metadata = self.sessions.get(sid, {})
        requested_privacy = (
            metadata.get("status", {}).get("privacyStatus") if isinstance(metadata, dict) else None
        )
        privacy = self.privacy_override or requested_privacy or "private"
        video_id = f"yt-video-{len(self.upload_puts)}"
        return web.json_response(
            {
                "kind": "youtube#video",
                "id": video_id,
                "snippet": metadata.get("snippet", {}),
                "status": {"privacyStatus": privacy},
            },
            status=200,
        )


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _state_from_url(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


def _youtube_ctx(tmp_path: Path, base_url: str, **overrides) -> AppContext:
    params = {
        "youtube_client_id": "yt-client-id",
        "youtube_client_secret": "yt-client-secret",
        "youtube_api_base_url": base_url,
        "youtube_oauth_base_url": base_url,
        "youtube_redirect_uri": "http://127.0.0.1:8080/youtube/callback",
    }
    params.update(overrides)
    return _make_ctx(tmp_path, **_keys(), **params)


def _add_account(
    ctx: AppContext,
    platform: str,
    *,
    tokens: dict,
    external_id: str,
    account_name: str,
    is_active: bool = False,
    expires_at=None,
) -> int:
    with ctx.session() as session:
        account = SocialAccount(
            platform=platform,
            account_name=account_name,
            external_account_id=external_id,
            encrypted_tokens=encrypt_json(ctx.settings, tokens),
            token_expires_at=expires_at or (utcnow() + timedelta(hours=1)),
            connection_status="connected",
            is_active=is_active,
        )
        session.add(account)
        session.flush()
        account_id = account.id
        account_service.ensure_active_account(session, platform)
        return account_id


def _callback_data(reply_markup) -> list[str]:
    if reply_markup is None:
        return []
    return [
        button.callback_data
        for row in reply_markup.inline_keyboard
        for button in row
        if button.callback_data
    ]


# ---------------------------------------------------------------------------
# OAuth YouTube и несколько аккаунтов
# ---------------------------------------------------------------------------


def test_youtube_oauth_multi_account_connect_switch_and_disconnect(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        port = _free_port()
        ctx = _youtube_ctx(
            tmp_path,
            base_url,
            oauth_callback_host="127.0.0.1",
            oauth_callback_port=port,
            youtube_redirect_uri=f"http://127.0.0.1:{port}/youtube/callback",
        )
        runner = await start_callback_server(ctx)
        assert runner is not None
        base = f"http://127.0.0.1:{port}"
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as http:
                # Ссылка авторизации Google
                with ctx.session() as session:
                    auth_url = oauth_service.create_authorization_url(ctx.settings, session, "youtube")
                    state_first = _state_from_url(auth_url)
                parsed = urlparse(auth_url)
                assert auth_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
                query = parse_qs(parsed.query)
                assert query["client_id"] == ["yt-client-id"]
                assert query["response_type"] == ["code"]
                assert query["redirect_uri"] == [f"{base}/youtube/callback"]
                assert query["access_type"] == ["offline"]
                assert query["prompt"] == ["consent"]
                assert "youtube.upload" in query["scope"][0]

                # Первый аккаунт через callback-сервер
                async with http.get(
                    f"{base}/youtube/callback", params={"code": "code-first", "state": state_first}
                ) as response:
                    assert response.status == 200
                    body = await response.text()
                    assert "успешно подключён" in body
                    assert "First Channel" in body
                    assert "YouTube" in body

                with ctx.session() as session:
                    accounts = list(
                        session.scalars(
                            select(SocialAccount)
                            .where(SocialAccount.platform == "youtube")
                            .order_by(SocialAccount.id.asc())
                        ).all()
                    )
                    assert len(accounts) == 1
                    first = accounts[0]
                    first_id = first.id
                    assert first.connection_status == "connected"
                    assert first.account_name == "First Channel"
                    assert first.external_account_id == "UC-first"
                    assert first.is_active is True
                    assert first.token_expires_at is not None
                    stored = first.encrypted_tokens or ""
                    assert "yt-access" not in stored
                    assert "yt-refresh" not in stored
                    tokens = decrypt_json(ctx.settings, stored)
                    assert tokens["access_token"] == "yt-access"
                    assert tokens["refresh_token"] == "yt-refresh"
                    assert tokens["channel_id"] == "UC-first"
                    assert tokens["email"] == "first@example.com"

                # Второй аккаунт той же платформы — создаётся отдельная запись
                with ctx.session() as session:
                    state_second = _state_from_url(
                        oauth_service.create_authorization_url(ctx.settings, session, "youtube")
                    )
                async with http.get(
                    f"{base}/youtube/callback", params={"code": "code-second", "state": state_second}
                ) as response:
                    assert response.status == 200
                    body = await response.text()
                    assert "Second Channel" in body

                with ctx.session() as session:
                    accounts = list(
                        session.scalars(
                            select(SocialAccount)
                            .where(SocialAccount.platform == "youtube")
                            .order_by(SocialAccount.id.asc())
                        ).all()
                    )
                    assert len(accounts) == 2
                    assert [a.account_name for a in accounts] == ["First Channel", "Second Channel"]
                    first, second = accounts
                    second_id = second.id
                    assert second.external_account_id == "UC-second"
                    assert second.connection_status == "connected"
                    # Новый подключённый аккаунт становится активным, прежний остаётся
                    assert second.is_active is True
                    assert first.is_active is False
                    assert decrypt_json(ctx.settings, second.encrypted_tokens or "")["access_token"] == "yt-access-2"
                    assert "yt-access-2" not in (second.encrypted_tokens or "")
                    grouped = content_service.list_social_accounts(session)
                    assert [view.account_name for view in grouped["youtube"]] == [
                        "First Channel",
                        "Second Channel",
                    ]
                    assert [view.is_active for view in grouped["youtube"]] == [False, True]

                # Переключение активного аккаунта владельцем
                with ctx.session() as session:
                    account_service.set_active_account(session, "youtube", first_id)
                with ctx.session() as session:
                    first = session.get(SocialAccount, first_id)
                    second = session.get(SocialAccount, second_id)
                    assert first.is_active is True
                    assert second.is_active is False
                    assert account_service.get_active_account(session, "youtube").id == first_id

                # Отключение одного аккаунта не затрагивает второй
                with ctx.session() as session:
                    oauth_service.disconnect_account(session, "youtube", second_id)
                with ctx.session() as session:
                    first = session.get(SocialAccount, first_id)
                    second = session.get(SocialAccount, second_id)
                    assert second.connection_status == "disconnected"
                    assert second.encrypted_tokens is None
                    assert second.is_active is False
                    assert first.connection_status == "connected"
                    assert first.is_active is True
                    grouped = content_service.list_social_accounts(session)
                    assert [view.account_name for view in grouped["youtube"]] == ["First Channel"]

                # Повторное подключение того же аккаунта обновляет запись, а не дублирует её
                with ctx.session() as session:
                    state_again = _state_from_url(
                        oauth_service.create_authorization_url(ctx.settings, session, "youtube")
                    )
                async with http.get(
                    f"{base}/youtube/callback", params={"code": "code-first", "state": state_again}
                ) as response:
                    assert response.status == 200
                with ctx.session() as session:
                    all_accounts = list(
                        session.scalars(
                            select(SocialAccount).where(SocialAccount.platform == "youtube")
                        ).all()
                    )
                    assert len(all_accounts) == 2
                    first = session.get(SocialAccount, first_id)
                    assert first.connection_status == "connected"
                    assert first.is_active is True
                    assert first.external_account_id == "UC-first"
                    assert session.scalar(
                        select(func.count())
                        .select_from(SocialAccount)
                        .where(
                            SocialAccount.platform == "youtube",
                            SocialAccount.external_account_id == "UC-first",
                        )
                    ) == 1
        finally:
            if runner is not None:
                await runner.cleanup()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_youtube_oauth_unconfigured_and_bad_code(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url)
        try:
            with ctx.session() as session:
                state = _state_from_url(
                    oauth_service.create_authorization_url(ctx.settings, session, "youtube")
                )
            with pytest.raises(oauth_service.OAuthError, match="Google отклонил авторизацию"):
                await oauth_service.complete_authorization(
                    ctx, "youtube", code="wrong-code", state=state
                )
            with ctx.session() as session:
                assert session.scalars(select(SocialAccount)).all() == []

            unconfigured = _make_ctx(tmp_path / "unconfigured", **_keys())
            try:
                with unconfigured.session() as session:
                    with pytest.raises(oauth_service.OAuthError, match="YouTube не настроен"):
                        oauth_service.create_authorization_url(
                            unconfigured.settings, session, "youtube"
                        )
            finally:
                unconfigured.dispose()
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Публикация YouTube Shorts
# ---------------------------------------------------------------------------


def test_youtube_publication_success_with_refresh_and_short_fields(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url)
        try:
            clip_id = seed_ready_clip(
                ctx,
                status="approved",
                description="Очень длинное описание яркого момента " * 30,
                hashtags=["funny", "clips"],
            )
            _enable(ctx, "youtube")
            account_id = _add_account(
                ctx,
                "youtube",
                tokens={
                    "access_token": "expired-token",
                    "refresh_token": "yt-refresh",
                    "channel_id": "UC-first",
                },
                external_id="UC-first",
                account_name="First Channel",
                expires_at=utcnow() - timedelta(hours=1),
            )
            with ctx.session() as session:
                publication = queue_publication(session, clip_id, "youtube")
                assert publication.account_id == account_id
                publication_id = publication.id

            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            processed = await process_pending_publications(ctx, notifier=notifier)
            assert processed == 1

            # Просроченный access_token обновлён через refresh_token
            refresh_requests = [
                item
                for item in server.token_requests
                if item.get("grant_type") == "refresh_token"
            ]
            assert len(refresh_requests) == 1
            assert refresh_requests[0]["refresh_token"] == "yt-refresh"
            assert refresh_requests[0]["client_id"] == "yt-client-id"

            assert len(server.upload_inits) == 1
            init = server.upload_inits[0]
            assert init["token"] == "yt-access-refreshed"
            assert init["query"]["uploadType"] == "resumable"
            assert init["query"]["part"] == "snippet,status"
            assert init["content_type"].startswith("application/json")
            assert init["upload_type"] == "video/mp4"
            metadata = init["metadata"]
            title = metadata["snippet"]["title"]
            description = metadata["snippet"]["description"]
            assert len(title) <= 100
            assert "#Shorts" in title
            assert len(description) <= 5000
            assert "#funny" in description
            assert "#Shorts" in description
            assert "shorts" in [tag.lower() for tag in metadata["snippet"]["tags"]]
            assert metadata["snippet"]["categoryId"] == "22"
            assert metadata["status"]["privacyStatus"] == "private"
            assert metadata["status"]["selfDeclaredMadeForKids"] is False

            assert len(server.upload_puts) == 1
            put = server.upload_puts[0]
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                file_bytes = (ctx.settings.storage_dir / clip.file_path).read_bytes()
            assert put["bytes"] == file_bytes
            assert put["content_type"] == "video/mp4"
            assert put["token"] == "yt-access-refreshed"

            with ctx.session() as session:
                publication = session.get(Publication, publication_id)
                assert publication.status == "published"
                assert publication.external_post_id == "yt-video-1"
                assert publication.external_url == "https://www.youtube.com/shorts/yt-video-1"
                assert publication.published_at is not None
                assert publication.error_message is None
                assert publication.account_name == "First Channel"
                assert session.get(Clip, clip_id).status == "published"
                events = [event.action for event in session.scalars(select(ClipEvent)).all()]
                assert "publication_confirmed" in events
                assert "publication_succeeded" in events

                account = session.get(SocialAccount, account_id)
                assert account.connection_status == "connected"
                tokens = decrypt_json(ctx.settings, account.encrypted_tokens or "")
                assert tokens["access_token"] == "yt-access-refreshed"
                assert tokens["refresh_token"] == "yt-refresh"
                expires_at = account.token_expires_at
                if expires_at.tzinfo is None:
                    from datetime import timezone

                    expires_at = expires_at.replace(tzinfo=timezone.utc)
                assert expires_at > utcnow() + timedelta(minutes=30)

            assert any(
                "YouTube Shorts подтвердил публикацию" in note
                and "yt-video-1" in note
                and "https://www.youtube.com/shorts/yt-video-1" in note
                and "First Channel" in note
                for note in notes
            )
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_youtube_publication_warns_when_privacy_is_forced_private(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url, youtube_privacy_status="public")
        try:
            server.privacy_override = "private"
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "youtube")
            _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "yt-access", "refresh_token": "yt-refresh"},
                external_id="UC-first",
                account_name="First Channel",
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "youtube")
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            assert server.upload_inits[0]["metadata"]["status"]["privacyStatus"] == "public"
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "published"
                assert publication.external_post_id == "yt-video-1"
                event = session.scalar(
                    select(ClipEvent).where(ClipEvent.action == "publication_succeeded")
                )
                assert event is not None
                assert "private" in (event.details or {}).get("note", "")
            assert any("YouTube сохранил видео с приватностью «private»" in note for note in notes)
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_youtube_upload_failure_is_not_published_and_can_be_retried(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url)
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "youtube")
            _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "yt-access", "refresh_token": "yt-refresh"},
                external_id="UC-first",
                account_name="First Channel",
            )
            server.fail_init = (
                400,
                {
                    "error": {
                        "code": 400,
                        "message": "The request contains an invalid argument.",
                        "errors": [{"reason": "badRequest"}],
                    }
                },
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "youtube")
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert publication.published_at is None
                assert publication.external_post_id is None
                assert "invalid argument" in (publication.error_message or "")
                assert "yt-video" not in (publication.error_message or "")
                assert session.get(Clip, clip_id).status == "publishing_failed"
            assert any("Не удалось опубликовать" in note for note in notes)
            assert not any("подтвердил публикацию" in note for note in notes)
            # Автоповтора нет
            assert await process_pending_publications(ctx, notifier=notifier) == 0
            assert len(server.upload_puts) == 0

            # Явная повторная попытка после исправления причины
            server.fail_init = None
            with ctx.session() as session:
                queue_publication(session, clip_id, "youtube")
            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "published"
                assert publication.external_post_id == "yt-video-1"
                assert publication.error_message is None
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_youtube_upload_rejected_token_marks_account_expired(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url)
        try:
            # 401 при загрузке (доступ отозван уже после «свежего» access_token)
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "youtube")
            account_id = _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "revoked-access", "refresh_token": "yt-refresh"},
                external_id="UC-first",
                account_name="First Channel",
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "youtube")
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert "Подключите аккаунт заново" in (publication.error_message or "")
                account = session.get(SocialAccount, account_id)
                assert account.connection_status == "expired"
        finally:
            ctx.dispose()
            await server.stop()

        # Просроченный refresh_token: аккаунт помечается expired, публикация failed
        server2 = FakeYouTubeServer()
        base_url2 = await server2.start()
        ctx2 = _youtube_ctx(tmp_path / "revoked", base_url2)
        try:
            server2.revoked_refresh_tokens.add("revoked-refresh")
            clip_id = seed_ready_clip(ctx2, status="approved")
            _enable(ctx2, "youtube")
            account_id = _add_account(
                ctx2,
                "youtube",
                tokens={"access_token": "expired", "refresh_token": "revoked-refresh"},
                external_id="UC-first",
                account_name="First Channel",
                expires_at=utcnow() - timedelta(hours=1),
            )
            with ctx2.session() as session:
                queue_publication(session, clip_id, "youtube")
            assert await process_pending_publications(ctx2) == 1
            with ctx2.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert "Подключите аккаунт заново" in (publication.error_message or "")
                account = session.get(SocialAccount, account_id)
                assert account.connection_status == "expired"
                assert server2.upload_inits == []
        finally:
            ctx2.dispose()
            await server2.stop()

    asyncio.run(scenario())


def test_youtube_not_configured_publication_fails_cleanly(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path, **_keys())
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "youtube")
            _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "yt-access", "refresh_token": "yt-refresh"},
                external_id="UC-first",
                account_name="First Channel",
            )
            with ctx.session() as session:
                publication = queue_publication(session, clip_id, "youtube")
                publication_id = publication.id
            with pytest.raises(Exception, match="YouTube не настроен"):
                await publish_publication(ctx, publication_id)
            with ctx.session() as session:
                session.get(Publication, publication_id).status = "pending"
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.get(Publication, publication_id)
                assert publication.status == "failed"
                assert "YouTube не настроен: заполните YOUTUBE_CLIENT_ID" in (
                    publication.error_message or ""
                )
                account = session.scalar(select(SocialAccount).where(SocialAccount.platform == "youtube"))
                assert account.connection_status == "connected"
            assert any("Не удалось опубликовать" in note for note in notes)
        finally:
            ctx.dispose()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Несколько аккаунтов: выбор цели публикации, переключение и интерфейс
# ---------------------------------------------------------------------------


def test_multi_account_publication_targeting_and_ui(tmp_path):
    async def scenario() -> None:
        server = FakeYouTubeServer()
        base_url = await server.start()
        ctx = _youtube_ctx(tmp_path, base_url)
        try:
            clip_id = seed_ready_clip(ctx, status="approved", hashtags=["funny", "shorts"])
            _enable(ctx, "youtube")
            first_id = _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "yt-access", "refresh_token": "yt-refresh"},
                external_id="UC-first",
                account_name="First Channel",
                is_active=True,
            )
            second_id = _add_account(
                ctx,
                "youtube",
                tokens={"access_token": "yt-access-2", "refresh_token": "yt-refresh-2"},
                external_id="UC-second",
                account_name="Second Channel",
                is_active=False,
            )

            with ctx.session() as session:
                view = get_approved_clip_view(session, clip_id)
                assert view is not None
                options = view.accounts_for("youtube")
                assert [item.account_id for item in options] == [first_id, second_id]
                assert [item.is_active for item in options] == [True, False]
                assert view.youtube_connected is True
                assert view.youtube_enabled is True
                assert view.youtube_status is None

            # Публикация по умолчанию идёт в активный аккаунт
            with ctx.session() as session:
                pub_first = queue_publication(session, clip_id, "youtube")
                assert pub_first.account_id == first_id
                assert pub_first.account_name == "First Channel"
                assert pub_first.status == "pending"
                # И в конкретный выбранный аккаунт — отдельная запись
                pub_second = queue_publication(session, clip_id, "youtube", second_id)
                assert pub_second.account_id == second_id
                assert pub_second.account_name == "Second Channel"
                assert pub_second.status == "pending"
                with pytest.raises(PublicationError, match="уже подтверждена"):
                    queue_publication(session, clip_id, "youtube", second_id)
                with pytest.raises(PublicationError, match="уже подтверждена"):
                    queue_publication(session, clip_id, "youtube")
                first_pub_id = pub_first.id
                second_pub_id = pub_second.id

            with ctx.session() as session:
                view = get_approved_clip_view(session, clip_id)
                assert view.youtube_status == "pending"
                statuses = {item.account_id: item.publication_status for item in view.accounts_for("youtube")}
                assert statuses == {first_id: "pending", second_id: "pending"}

            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 2
            assert [item["token"] for item in server.upload_inits] == ["yt-access", "yt-access-2"]
            with ctx.session() as session:
                first_pub = session.get(Publication, first_pub_id)
                second_pub = session.get(Publication, second_pub_id)
                assert first_pub.status == "published"
                assert second_pub.status == "published"
                assert first_pub.external_post_id == "yt-video-1"
                assert second_pub.external_post_id == "yt-video-2"
                assert first_pub.external_url == "https://www.youtube.com/shorts/yt-video-1"
                assert second_pub.external_url == "https://www.youtube.com/shorts/yt-video-2"
                assert session.get(Clip, clip_id).status == "published"
                view = get_approved_clip_view(session, clip_id)
                options = view.accounts_for("youtube")
                assert [item.publication_status for item in options] == ["published", "published"]
            assert any("First Channel" in note and "yt-video-1" in note for note in notes)
            assert any("Second Channel" in note and "yt-video-2" in note for note in notes)

            # Переключение активного аккаунта меняет цель публикации по умолчанию
            with ctx.session() as session:
                account_service.set_active_account(session, "youtube", second_id)
            clip2_id = seed_ready_clip(ctx, username="demo2", status="approved")
            with ctx.session() as session:
                view_before = get_approved_clip_view(session, clip2_id)
                pub = queue_publication(session, clip2_id, "youtube")
                assert pub.account_id == second_id
                assert pub.account_name == "Second Channel"
                view_after = get_approved_clip_view(session, clip2_id)
                accounts_map = content_service.list_social_accounts(session)
                values = get_all_settings(session)

            # Клавиатуры и тексты для нескольких аккаунтов
            assert view_before is not None and view_after is not None
            before_kb = _callback_data(keyboards.publication_clip_keyboard(view_before))
            assert f"pub:pick:{clip2_id}:youtube:{first_id}" in before_kb
            assert f"pub:pick:{clip2_id}:youtube:{second_id}" in before_kb
            assert f"pub:pick:{clip2_id}:youtube" not in before_kb
            # Аккаунт, в который публикация уже поставлена в очередь, скрыт из кнопок
            after_kb = _callback_data(keyboards.publication_clip_keyboard(view_after))
            assert f"pub:pick:{clip2_id}:youtube:{first_id}" in after_kb
            assert f"pub:pick:{clip2_id}:youtube:{second_id}" not in after_kb
            clip_text = texts.publication_clip_text(view_before)
            assert "First Channel" in clip_text
            assert "Second Channel" in clip_text
            assert "YouTube Shorts" in clip_text

            confirm_kb = _callback_data(
                keyboards.publication_confirm_keyboard(clip2_id, "youtube", second_id)
            )
            assert f"pub:confirm:{clip2_id}:youtube:{second_id}" in confirm_kb
            confirm_text = texts.publication_confirm_text(
                view_before,
                "youtube",
                "Описание #funny",
                paused=False,
                account_name="Second Channel",
                status=None,
            )
            assert "Second Channel" in confirm_text
            assert "YouTube Data API v3" in confirm_text
            assert "#Shorts" in confirm_text

            pubs_kb = _callback_data(
                keyboards.publications_keyboard(
                    accounts_map, [], {"tiktok": False, "instagram": False, "youtube": True}
                )
            )
            assert f"pub:active:youtube:{first_id}" in pubs_kb
            assert f"pub:active:youtube:{second_id}" in pubs_kb
            assert f"pub:disconnect:youtube:{first_id}" in pubs_kb
            assert f"pub:disconnect:youtube:{second_id}" in pubs_kb
            assert "pub:connect:youtube" in pubs_kb
            assert "pub:connect:tiktok" in pubs_kb
            pubs_text = texts.publications_text(accounts_map, [])
            assert "аккаунтов: 2" in pubs_text
            assert "First Channel" in pubs_text
            assert "Second Channel" in pubs_text
            assert "⭐ активный" in pubs_text

            settings_text = texts.settings_text(values, None)
            assert "Публикация в YouTube Shorts" in settings_text
            assert texts.settings_button_label("youtube_publishing_enabled", True) == "📤 YouTube: вкл"
            settings_kb = _callback_data(keyboards.settings_keyboard(values))
            assert "settings:cycle:youtube_publishing_enabled" in settings_kb
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_multi_account_schema_allows_several_accounts_and_publications(tmp_path):
    ctx = _make_ctx(tmp_path, **_keys())
    try:
        clip_id = seed_ready_clip(ctx, status="approved")
        with ctx.session() as session:
            first = SocialAccount(
                platform="tiktok",
                account_name="creator_one",
                external_account_id="open-1",
                connection_status="connected",
                is_active=True,
            )
            second = SocialAccount(
                platform="tiktok",
                account_name="creator_two",
                external_account_id="open-2",
                connection_status="connected",
            )
            session.add_all([first, second])
            session.flush()
            first_id, second_id = first.id, second.id
            a = Publication(clip_id=clip_id, platform="tiktok", account_id=first_id, status="pending")
            b = Publication(clip_id=clip_id, platform="tiktok", account_id=second_id, status="pending")
            session.add_all([a, b])
            session.flush()
            assert session.scalar(select(func.count()).select_from(Publication)) == 2

        # Тот же external_account_id на той же платформе — дубликат запрещён
        with ctx.session() as session:
            session.add(
                SocialAccount(
                    platform="tiktok",
                    account_name="duplicate",
                    external_account_id="open-1",
                    connection_status="connected",
                )
            )
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()

        # Та же нарезка/платформа/аккаунт — дубликат публикации запрещён
        with ctx.session() as session:
            session.add(
                Publication(clip_id=clip_id, platform="tiktok", account_id=first_id, status="pending")
            )
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()

        # Неизвестная платформа по-прежнему запрещена
        with ctx.session() as session:
            session.add(
                SocialAccount(platform="facebook", account_name="fb", external_account_id="fb-1")
            )
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()
    finally:
        ctx.dispose()
