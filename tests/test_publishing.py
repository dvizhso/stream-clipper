"""Тесты публикации: шифрование токенов, очередь подтверждения, TikTok и Instagram.

Все запросы к платформам идут на локальные фальшивые серверы; реальная сеть
и настоящие токены не используются. Публикация считается успешной только после
подтверждения со стороны API платформы.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from aiohttp import web
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.context import AppContext
from app.models import Clip, ClipEvent, Publication, SocialAccount
from app.models.base import utcnow
from app.publishing.publisher import PublishingError, publish_publication
from app.publishing.tiktok import TikTokAPIError, TikTokClient
from app.publishing.tokens import TokenCryptoError, decrypt_json, encrypt_json
from app.services.migrations import run_migrations
from app.services.publication_service import (
    PublicationError,
    get_approved_clip_view,
    list_clips_for_publication,
    process_pending_publications,
    queue_publication,
    recover_interrupted_publications,
    refresh_clip_publication_status,
)
from app.services.settings_service import set_setting
from app.utils.logging import configure_logging, ensure_storage_dirs
from tests.conftest import make_settings, seed_ready_clip


# ---------------------------------------------------------------------------
# Фальшивые серверы платформ
# ---------------------------------------------------------------------------


class FakeTikTokServer:
    def __init__(self) -> None:
        self.status_sequence = ["PROCESSING_UPLOAD", "PUBLISH_COMPLETE"]
        self.fail_reason = "spam_violation"
        self.privacy_options = ["SELF_ONLY"]
        self.max_duration = 300
        self.init_requests: list[dict] = []
        self.uploads: list[dict] = []
        self.status_requests: list[dict] = []
        self.token_requests: list[dict] = []
        self.base_url = ""
        self._app = web.Application()
        self._app.router.add_post("/v2/post/publish/creator_info/query/", self._creator_info)
        self._app.router.add_post("/v2/post/publish/video/init/", self._init)
        self._app.router.add_put("/upload/{publish_id}", self._upload)
        self._app.router.add_post("/v2/post/publish/status/fetch/", self._status)
        self._app.router.add_post("/v2/oauth/token/", self._token)
        self._app.router.add_get("/v2/user/info/", self._user_info)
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
    def _ok(data: dict) -> web.Response:
        return web.json_response({"data": data, "error": {"code": "ok", "message": "", "log_id": "test"}})

    @staticmethod
    def _check_auth(request: web.Request) -> web.Response | None:
        if request.headers.get("Authorization") != "Bearer tok-tiktok-access":
            return web.json_response(
                {"error": {"code": "access_token_invalid", "message": "invalid token"}}, status=401
            )
        return None

    async def _creator_info(self, request: web.Request) -> web.Response:
        error = self._check_auth(request)
        if error is not None:
            return error
        return self._ok(
            {"privacy_level_options": self.privacy_options, "max_video_post_duration_sec": self.max_duration}
        )

    async def _init(self, request: web.Request) -> web.Response:
        error = self._check_auth(request)
        if error is not None:
            return error
        body = await request.json()
        self.init_requests.append(body)
        publish_id = f"pub-{len(self.init_requests)}"
        return self._ok({"publish_id": publish_id, "upload_url": f"{self.base_url}/upload/{publish_id}"})

    async def _upload(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.uploads.append(
            {
                "publish_id": request.match_info["publish_id"],
                "bytes": body,
                "content_type": request.headers.get("Content-Type"),
                "content_range": request.headers.get("Content-Range"),
            }
        )
        return web.json_response({}, status=201)

    async def _status(self, request: web.Request) -> web.Response:
        error = self._check_auth(request)
        if error is not None:
            return error
        body = await request.json()
        self.status_requests.append(body)
        index = min(len(self.status_requests) - 1, len(self.status_sequence) - 1)
        status = self.status_sequence[index]
        if status == "FAILED":
            return self._ok({"status": "FAILED", "fail_reason": self.fail_reason})
        return self._ok({"status": status})

    async def _token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.token_requests.append(form)
        if form.get("code") == "bad-code":
            return web.json_response({"error": "invalid_grant", "error_description": "code expired"}, status=400)
        return web.json_response(
            {
                "access_token": "tok-tiktok-access",
                "refresh_token": "tok-tiktok-refresh",
                "open_id": "open-123",
                "expires_in": 86400,
                "refresh_expires_in": 31536000,
                "scope": "user.info.basic,video.publish",
            }
        )

    async def _user_info(self, request: web.Request) -> web.Response:
        error = self._check_auth(request)
        if error is not None:
            return error
        return self._ok({"open_id": "open-123", "display_name": "Demo Creator", "username": "demo_creator"})


class FakeInstagramServer:
    def __init__(self) -> None:
        self.media_requests: list[dict] = []
        self.publish_requests: list[dict] = []
        self.container_status = "FINISHED"
        self.media_id = "media-456"
        self.permalink = "https://www.instagram.com/reel/media-456/"
        self.base_url = ""
        self._app = web.Application()
        self._app.router.add_get("/v21.0/oauth/access_token", self._oauth_token)
        self._app.router.add_get("/v21.0/me/accounts", self._accounts)
        self._app.router.add_post("/v21.0/{ig_user}/media", self._create_media)
        self._app.router.add_post("/v21.0/{ig_user}/media_publish", self._publish_media)
        self._app.router.add_get("/v21.0/{object_id}", self._get_object)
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

    async def _oauth_token(self, request: web.Request) -> web.Response:
        if request.query.get("grant_type") == "fb_exchange_token":
            if request.query.get("fb_exchange_token") != "short-token":
                return web.json_response({"error": {"message": "bad short token"}}, status=400)
            return web.json_response({"access_token": "long-user-token", "expires_in": 5184000})
        if request.query.get("code") != "ig-code":
            return web.json_response({"error": {"message": "bad code"}}, status=400)
        return web.json_response({"access_token": "short-token"})

    async def _accounts(self, request: web.Request) -> web.Response:
        if request.query.get("access_token") != "long-user-token":
            return web.json_response({"error": {"message": "bad user token"}}, status=401)
        return web.json_response(
            {
                "data": [
                    {
                        "id": "page-1",
                        "name": "Demo Page",
                        "access_token": "page-token-1",
                        "instagram_business_account": {"id": "17841400000000001", "username": "demo.ig"},
                    }
                ]
            }
        )

    async def _create_media(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.media_requests.append({"ig_user": request.match_info["ig_user"], **form})
        return web.json_response({"id": "container-123"})

    async def _publish_media(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.publish_requests.append({"ig_user": request.match_info["ig_user"], **form})
        return web.json_response({"id": self.media_id})

    async def _get_object(self, request: web.Request) -> web.Response:
        object_id = request.match_info["object_id"]
        fields = request.query.get("fields", "")
        if fields == "permalink":
            return web.json_response({"id": object_id, "permalink": self.permalink})
        if self.container_status in ("ERROR", "EXPIRED"):
            return web.json_response(
                {"status_code": self.container_status, "status": "Video processing failed"}
            )
        return web.json_response({"id": object_id, "status_code": self.container_status})


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def _make_ctx(tmp_path: Path, **overrides) -> AppContext:
    settings = make_settings(tmp_path, **overrides)
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)
    return AppContext.create(settings)


def _connect_account(
    ctx: AppContext,
    platform: str,
    *,
    tokens: dict,
    external_id: str | None = None,
    account_name: str = "Demo",
    expires_at=None,
) -> None:
    with ctx.session() as session:
        account = SocialAccount(
            platform=platform,
            account_name=account_name,
            external_account_id=external_id,
            encrypted_tokens=encrypt_json(ctx.settings, tokens),
            token_expires_at=expires_at or (utcnow() + timedelta(days=1)),
            connection_status="connected",
        )
        session.add(account)


def _enable(ctx: AppContext, platform: str, value: bool = True) -> None:
    with ctx.session() as session:
        set_setting(session, f"{platform}_publishing_enabled", value)


def _keys() -> dict:
    return {"token_encryption_key": Fernet.generate_key().decode("ascii")}


# ---------------------------------------------------------------------------
# Шифрование токенов
# ---------------------------------------------------------------------------


def test_token_encryption_roundtrip_and_errors(tmp_path):
    settings = make_settings(tmp_path, **_keys())
    payload = {"access_token": "secret-access-token", "refresh_token": "secret-refresh"}
    encrypted = encrypt_json(settings, payload)
    assert "secret-access-token" not in encrypted
    assert "secret-refresh" not in encrypted
    assert decrypt_json(settings, encrypted) == payload
    # Два шифрования одного и того же дают разный шифротекст (Fernet IV)
    assert encrypt_json(settings, payload) != encrypted

    no_key = make_settings(tmp_path / "nokey")
    with pytest.raises(TokenCryptoError, match="TOKEN_ENCRYPTION_KEY"):
        encrypt_json(no_key, payload)

    other = make_settings(tmp_path / "other", token_encryption_key=Fernet.generate_key().decode("ascii"))
    with pytest.raises(TokenCryptoError, match="расшифровать"):
        decrypt_json(other, encrypted)

    broken = make_settings(tmp_path / "broken", token_encryption_key="not-a-valid-fernet-key")
    with pytest.raises(TokenCryptoError, match="некорректен"):
        encrypt_json(broken, payload)


# ---------------------------------------------------------------------------
# Очередь публикации: явное подтверждение и статусы
# ---------------------------------------------------------------------------


def test_queue_publication_requires_approval_settings_and_account(tmp_path):
    ctx = _make_ctx(tmp_path, **_keys())
    try:
        clip_id = seed_ready_clip(ctx, status="ready_for_review")
        with ctx.session() as session:
            # Нарезка ещё не одобрена
            with pytest.raises(PublicationError, match="Сначала одобрите"):
                queue_publication(session, clip_id, "tiktok")

        with ctx.session() as session:
            clip = session.get(Clip, clip_id)
            clip.status = "approved"

        with ctx.session() as session:
            # Платформа выключена
            with pytest.raises(PublicationError, match="отключена"):
                queue_publication(session, clip_id, "tiktok")
            # Неизвестная платформа
            with pytest.raises(PublicationError, match="Неизвестная платформа"):
                queue_publication(session, clip_id, "facebook")

        _enable(ctx, "tiktok")
        with ctx.session() as session:
            # Аккаунт не подключён
            with pytest.raises(PublicationError, match="не подключён"):
                queue_publication(session, clip_id, "tiktok")

        _connect_account(
            ctx, "tiktok", tokens={"access_token": "tok-tiktok-access", "refresh_token": "r", "open_id": "open-123"}
        )
        with ctx.session() as session:
            pub = queue_publication(session, clip_id, "tiktok")
            assert pub.status == "pending"
            assert session.get(Clip, clip_id).status == "ready_to_publish"
            # Повторное подтверждение, пока публикация в очереди, запрещено
            with pytest.raises(PublicationError, match="уже подтверждена"):
                queue_publication(session, clip_id, "tiktok")

        with ctx.session() as session:
            pub = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
            pub.status = "failed"
            pub.error_message = "сбой"
            session.flush()
            refresh_clip_publication_status(session, clip_id)
            assert session.get(Clip, clip_id).status == "publishing_failed"
        # Сбой → можно явно повторить (ошибка внутри сессии откатывает её, поэтому отдельная сессия)
        with ctx.session() as session:
            pub = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
            retry = queue_publication(session, clip_id, "tiktok")
            assert retry.id == pub.id
            assert retry.status == "pending"
            assert retry.error_message is None
            assert session.get(Clip, clip_id).status == "ready_to_publish"

        with ctx.session() as session:
            pub = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
            pub.status = "published"
            pub.external_post_id = "post-1"

        # Опубликовано → повтор не нужен
        with ctx.session() as session:
            with pytest.raises(PublicationError, match="уже опубликована"):
                queue_publication(session, clip_id, "tiktok")

        with ctx.session() as session:
            view = get_approved_clip_view(session, clip_id)
            assert view is not None
            assert view.tiktok_status == "published"
            assert view.tiktok_enabled is True
            assert view.tiktok_connected is True
            assert view.instagram_connected is False
            assert [item.clip_id for item in list_clips_for_publication(session)] == [clip_id]
    finally:
        ctx.dispose()


def test_queue_publication_rejects_clip_without_file(tmp_path):
    ctx = _make_ctx(tmp_path, **_keys())
    try:
        clip_id = seed_ready_clip(ctx, status="approved", with_file=False)
        _enable(ctx, "tiktok")
        _connect_account(ctx, "tiktok", tokens={"access_token": "x"})
        with ctx.session() as session:
            with pytest.raises(PublicationError, match="нет готового видеофайла"):
                queue_publication(session, clip_id, "tiktok")
    finally:
        ctx.dispose()


# ---------------------------------------------------------------------------
# TikTok
# ---------------------------------------------------------------------------


def test_tiktok_publication_success_via_worker_queue(tmp_path):
    async def scenario() -> None:
        server = FakeTikTokServer()
        base_url = await server.start()
        ctx = _make_ctx(
            tmp_path,
            **_keys(),
            tiktok_client_key="test-key",
            tiktok_client_secret="test-secret",
            tiktok_api_base_url=base_url,
            tiktok_redirect_uri="http://127.0.0.1:8080/tiktok/callback",
            tiktok_privacy_level="PUBLIC_TO_EVERYONE",
        )
        try:
            clip_id = seed_ready_clip(
                ctx, status="approved", description="Очень длинное описание " * 30, hashtags=["funny", "clips"]
            )
            _enable(ctx, "tiktok")
            _connect_account(
                ctx,
                "tiktok",
                tokens={"access_token": "tok-tiktok-access", "refresh_token": "r", "open_id": "open-123"},
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "tiktok")

            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            # Неаудированное приложение: доступен только SELF_ONLY — публикация не должна стать публичной
            server.privacy_options = ["SELF_ONLY"]
            processed = await process_pending_publications(ctx, notifier=notifier)
            assert processed == 1

            init_body = server.init_requests[0]
            assert init_body["source_info"]["source"] == "FILE_UPLOAD"
            assert init_body["source_info"]["total_chunk_count"] == 1
            assert init_body["post_info"]["privacy_level"] == "SELF_ONLY"
            assert len(init_body["post_info"]["title"]) <= 150
            assert "#funny" in init_body["post_info"]["title"]

            assert len(server.uploads) == 1
            upload = server.uploads[0]
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                file_bytes = (ctx.settings.storage_dir / clip.file_path).read_bytes()
            assert upload["bytes"] == file_bytes
            assert upload["content_type"] == "video/mp4"
            assert upload["content_range"] == f"bytes 0-{len(file_bytes) - 1}/{len(file_bytes)}"
            # Фальшивый TikTok обработал статус PROCESSING_UPLOAD → PUBLISH_COMPLETE
            assert len(server.status_requests) >= 2 or server.status_sequence == ["PUBLISH_COMPLETE"]

            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "published"
                assert publication.external_post_id == "pub-1"
                assert publication.published_at is not None
                assert publication.error_message is None
                clip = session.get(Clip, clip_id)
                assert clip.status == "published"
                events = [event.action for event in session.scalars(select(ClipEvent)).all()]
                assert "publication_confirmed" in events
                assert "publication_succeeded" in events

            assert any("TikTok подтвердил публикацию" in note and "pub-1" in note for note in notes)
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_tiktok_publication_failure_is_not_reported_as_published(tmp_path):
    async def scenario() -> None:
        server = FakeTikTokServer()
        base_url = await server.start()
        ctx = _make_ctx(
            tmp_path,
            **_keys(),
            tiktok_client_key="test-key",
            tiktok_client_secret="test-secret",
            tiktok_api_base_url=base_url,
        )
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "tiktok")
            _connect_account(ctx, "tiktok", tokens={"access_token": "tok-tiktok-access"})
            with ctx.session() as session:
                queue_publication(session, clip_id, "tiktok")

            server.status_sequence = ["FAILED"]
            server.fail_reason = "spam_violation"
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert publication.published_at is None
                assert "spam_violation" in (publication.error_message or "")
                assert session.get(Clip, clip_id).status == "publishing_failed"
            assert any("Не удалось опубликовать" in note for note in notes)
            assert not any("подтвердил публикацию" in note for note in notes)

            # Автоповтора нет: следующий проход очереди ничего не делает
            assert await process_pending_publications(ctx, notifier=notifier) == 0

            # Явная повторная попытка после исправления причины
            server.status_sequence = ["PUBLISH_COMPLETE"]
            with ctx.session() as session:
                queue_publication(session, clip_id, "tiktok")
            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "published"
                assert publication.external_post_id == "pub-2"
                assert publication.error_message is None
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_tiktok_inbox_and_timeout_are_failures(tmp_path):
    async def scenario() -> None:
        server = FakeTikTokServer()
        base_url = await server.start()
        try:
            video = tmp_path / "video.mp4"
            video.write_bytes(b"0" * 2048)

            # SEND_TO_USER_INBOX — видео не опубликовано, а отправлено в черновики
            server.status_sequence = ["SEND_TO_USER_INBOX"]
            client = TikTokClient("k", "s", api_base_url=base_url, poll_attempts=2, poll_interval=0.01)
            try:
                with pytest.raises(TikTokAPIError, match="черновики"):
                    await client.publish_video(
                        "tok-tiktok-access", video, title="t", privacy_level="SELF_ONLY"
                    )
            finally:
                await client.close()

            # Статус так и не стал PUBLISH_COMPLETE
            server.status_requests.clear()
            server.status_sequence = ["PROCESSING_UPLOAD"]
            client = TikTokClient("k", "s", api_base_url=base_url, poll_attempts=2, poll_interval=0.01)
            try:
                with pytest.raises(TikTokAPIError, match="не подтвердил публикацию"):
                    await client.publish_video(
                        "tok-tiktok-access", video, title="t", privacy_level="SELF_ONLY"
                    )
            finally:
                await client.close()

            # Слишком длинное видео для аккаунта
            server.max_duration = 10
            client = TikTokClient("k", "s", api_base_url=base_url, poll_attempts=2, poll_interval=0.01)
            try:
                with pytest.raises(TikTokAPIError, match="длиннее допустимого"):
                    await client.publish_video(
                        "tok-tiktok-access", video, title="t", privacy_level="SELF_ONLY", duration_seconds=30.0
                    )
            finally:
                await client.close()

            # Неверный токен
            client = TikTokClient("k", "s", api_base_url=base_url, poll_attempts=2, poll_interval=0.01)
            try:
                with pytest.raises(TikTokAPIError, match="access_token_invalid"):
                    await client.publish_video(
                        "wrong-token", video, title="t", privacy_level="SELF_ONLY"
                    )
            finally:
                await client.close()
        finally:
            await server.stop()

    asyncio.run(scenario())


def test_tiktok_rejected_token_marks_account_expired(tmp_path):
    async def scenario() -> None:
        server = FakeTikTokServer()
        base_url = await server.start()
        ctx = _make_ctx(
            tmp_path,
            **_keys(),
            tiktok_client_key="test-key",
            tiktok_client_secret="test-secret",
            tiktok_api_base_url=base_url,
        )
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "tiktok")
            _connect_account(ctx, "tiktok", tokens={"access_token": "expired-token"})
            with ctx.session() as session:
                queue_publication(session, clip_id, "tiktok")
            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert "Подключите аккаунт заново" in (publication.error_message or "")
                account = session.scalar(select(SocialAccount).where(SocialAccount.platform == "tiktok"))
                assert account.connection_status == "expired"
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Instagram
# ---------------------------------------------------------------------------


def test_instagram_publication_success_with_public_media_url(tmp_path):
    async def scenario() -> None:
        server = FakeInstagramServer()
        base_url = await server.start()
        ctx = _make_ctx(
            tmp_path,
            **_keys(),
            instagram_app_id="ig-app",
            instagram_app_secret="ig-secret",
            instagram_api_base_url=base_url,
            instagram_public_media_base_url="https://media.example.test",
        )
        try:
            clip_id = seed_ready_clip(ctx, status="approved", hashtags=["reels", "funny"])
            _enable(ctx, "instagram")
            _connect_account(
                ctx,
                "instagram",
                tokens={"access_token": "page-token-1", "page_access_token": "page-token-1"},
                external_id="17841400000000001",
                account_name="demo.ig",
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "instagram")

            notes: list[str] = []

            async def notifier(text: str) -> None:
                notes.append(text)

            assert await process_pending_publications(ctx, notifier=notifier) == 1

            media_request = server.media_requests[0]
            assert media_request["ig_user"] == "17841400000000001"
            assert media_request["media_type"] == "REELS"
            assert media_request["access_token"] == "page-token-1"
            assert media_request["video_url"] == f"https://media.example.test/media/clip_{clip_id}.mp4"
            assert "#reels" in media_request["caption"]
            assert server.publish_requests[0]["creation_id"] == "container-123"

            export_file = ctx.settings.storage_dir / "exports" / f"clip_{clip_id}.mp4"
            assert export_file.is_file()
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                assert export_file.read_bytes() == (ctx.settings.storage_dir / clip.file_path).read_bytes()
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "published"
                assert publication.external_post_id == "media-456"
                assert publication.external_url == "https://www.instagram.com/reel/media-456/"
                assert session.get(Clip, clip_id).status == "published"
            assert any("Instagram подтвердил публикацию" in note and "media-456" in note for note in notes)
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_instagram_publication_fails_cleanly_without_public_url_or_processing(tmp_path):
    async def scenario() -> None:
        server = FakeInstagramServer()
        base_url = await server.start()
        ctx = _make_ctx(
            tmp_path,
            **_keys(),
            instagram_app_id="ig-app",
            instagram_app_secret="ig-secret",
            instagram_api_base_url=base_url,
            instagram_public_media_base_url=None,
        )
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "instagram")
            _connect_account(
                ctx,
                "instagram",
                tokens={"access_token": "page-token-1"},
                external_id="17841400000000001",
            )
            with ctx.session() as session:
                queue_publication(session, clip_id, "instagram")
            assert await process_pending_publications(ctx) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert "INSTAGRAM_PUBLIC_MEDIA_BASE_URL" in (publication.error_message or "")
                assert session.get(Clip, clip_id).status == "publishing_failed"

            # Теперь публичный адрес есть, но Instagram не смог обработать видео
            ctx.settings.instagram_public_media_base_url = "https://media.example.test"
            server.container_status = "ERROR"
            with ctx.session() as session:
                queue_publication(session, clip_id, "instagram")
            assert await process_pending_publications(ctx) == 1
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication.status == "failed"
                assert "не смог обработать видео" in (publication.error_message or "")
                assert publication.external_post_id is None
                assert server.publish_requests == []
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_interrupted_publications_recovered_as_failed_without_auto_retry(tmp_path):
    ctx = _make_ctx(tmp_path, **_keys())
    try:
        clip_id = seed_ready_clip(ctx, status="approved")
        _enable(ctx, "tiktok")
        _connect_account(ctx, "tiktok", tokens={"access_token": "tok"})
        with ctx.session() as session:
            publication = Publication(clip_id=clip_id, platform="tiktok", status="publishing")
            session.add(publication)
            clip = session.get(Clip, clip_id)
            clip.status = "publishing"
        assert recover_interrupted_publications(ctx) == 1
        with ctx.session() as session:
            publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
            assert publication.status == "failed"
            assert "Проверьте аккаунт платформы вручную" in (publication.error_message or "")
            clip = session.get(Clip, clip_id)
            assert clip.status == "publishing_failed"
            # В очередь автоматически не возвращается
            assert session.scalars(select(Publication).where(Publication.status == "pending")).all() == []
        # Повторный вызов ничего не меняет
        assert recover_interrupted_publications(ctx) == 0
    finally:
        ctx.dispose()


def test_publish_publication_errors_when_platform_not_configured(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path, **_keys())
        try:
            clip_id = seed_ready_clip(ctx, status="approved")
            _enable(ctx, "tiktok")
            _connect_account(ctx, "tiktok", tokens={"access_token": "tok"})
            with ctx.session() as session:
                publication = Publication(clip_id=clip_id, platform="tiktok", status="publishing")
                session.add(publication)
                session.flush()
                publication_id = publication.id
            with pytest.raises(PublishingError, match="TikTok не настроен"):
                await publish_publication(ctx, publication_id)
        finally:
            ctx.dispose()

    asyncio.run(scenario())
