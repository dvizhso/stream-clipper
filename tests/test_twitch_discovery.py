"""Тесты официального Twitch API (на фальшивом сервере) и мониторинга стримеров."""

from __future__ import annotations

import asyncio

from aiohttp import web
from sqlalchemy import select

from app.context import AppContext
from app.integrations.twitch import TwitchClient, TwitchError, parse_twitch_duration
from app.models import Stream, Streamer
from app.services import streamer_service
from app.services.migrations import run_migrations
from app.services.twitch_discovery import discover_twitch
from app.utils.logging import configure_logging, ensure_storage_dirs
from tests.conftest import make_settings


class FakeTwitchServer:
    TOKEN = "fake-app-access-token"

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.fail_clips = False
        self.users = {"demo": {"id": "1001", "login": "demo", "display_name": "Demo"}}
        self.clips = {
            "1001": [
                {
                    "id": "clip-1",
                    "url": "https://clips.twitch.tv/clip-1",
                    "title": "Epic fail",
                    "duration": 28.4,
                    "created_at": "2026-01-02T10:00:00Z",
                    "view_count": 120,
                }
            ]
        }
        self.videos = {
            "1001": [
                {
                    "id": "vod-1",
                    "url": "https://www.twitch.tv/videos/vod-1",
                    "title": "Полный стрим",
                    "duration": "1h2m3s",
                    "created_at": "2026-01-02T12:00:00Z",
                    "type": "archive",
                }
            ]
        }
        self._app = web.Application()
        self._app.router.add_post("/oauth2/token", self._token)
        self._app.router.add_get("/helix/users", self._users)
        self._app.router.add_get("/helix/clips", self._clips)
        self._app.router.add_get("/helix/videos", self._videos)
        self._runner: web.AppRunner | None = None
        self.base_url = ""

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

    async def _token(self, request: web.Request) -> web.Response:
        data = await request.post()
        self.requests.append(("token", dict(data)))
        if data.get("client_id") != "test-client" or data.get("client_secret") != "test-secret":
            return web.json_response({"message": "invalid client"}, status=400)
        return web.json_response({"access_token": self.TOKEN, "expires_in": 3600, "token_type": "bearer"})

    def _authorized(self, request: web.Request) -> web.Response | None:
        if request.headers.get("Client-Id") != "test-client":
            return web.json_response({"message": "missing client id"}, status=401)
        if request.headers.get("Authorization") != f"Bearer {self.TOKEN}":
            return web.json_response({"message": "invalid token"}, status=401)
        return None

    async def _users(self, request: web.Request) -> web.Response:
        self.requests.append(("users", dict(request.query)))
        error = self._authorized(request)
        if error is not None:
            return error
        login = request.query.get("login", "").lower()
        user = self.users.get(login)
        return web.json_response({"data": [user] if user else []})

    async def _clips(self, request: web.Request) -> web.Response:
        self.requests.append(("clips", dict(request.query)))
        error = self._authorized(request)
        if error is not None:
            return error
        if self.fail_clips:
            return web.json_response({"message": "temporary failure"}, status=500)
        return web.json_response({"data": self.clips.get(request.query.get("broadcaster_id", ""), [])})

    async def _videos(self, request: web.Request) -> web.Response:
        self.requests.append(("videos", dict(request.query)))
        error = self._authorized(request)
        if error is not None:
            return error
        return web.json_response({"data": self.videos.get(request.query.get("user_id", ""), [])})


def _make_ctx(tmp_path, base_url: str) -> AppContext:
    settings = make_settings(
        tmp_path,
        twitch_client_id="test-client",
        twitch_client_secret="test-secret",
        twitch_api_base_url=base_url,
    )
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)
    return AppContext.create(settings)


def test_parse_twitch_duration():
    assert parse_twitch_duration("1h2m3s") == 3723
    assert parse_twitch_duration("45s") == 45
    assert parse_twitch_duration("2m") == 120
    assert parse_twitch_duration(None) == 0
    assert parse_twitch_duration("abc") == 0


def test_discover_twitch_saves_metadata_and_skips_duplicates(tmp_path):
    async def scenario() -> None:
        server = FakeTwitchServer()
        base_url = await server.start()
        ctx = _make_ctx(tmp_path, base_url)
        try:
            with ctx.session() as session:
                disabled = streamer_service.create_streamer(session, "disabled")
                streamer_service.set_tracking_enabled(session, disabled, False)
                demo = streamer_service.create_streamer(session, "demo")
                demo_id = demo.id

            result = await discover_twitch(ctx)
            assert result.configured is True
            assert result.checked_streamers == 1, "стримеры с выключенным отслеживанием пропускаются"
            assert result.new_items == 2
            assert result.errors == []
            assert any("Epic fail" in title for title in result.new_titles)

            with ctx.session() as session:
                streams = list(session.scalars(select(Stream).order_by(Stream.id)).all())
                assert len(streams) == 2
                by_type = {stream.source_type: stream for stream in streams}
                assert set(by_type) == {"clip", "vod"}
                clip = by_type["clip"]
                assert clip.status == "awaiting_source"
                assert clip.source_path is None, "Twitch API не даёт файл — только метаданные"
                assert clip.source_id == "clip-1"
                assert clip.source_url == "https://clips.twitch.tv/clip-1"
                assert clip.duration_seconds == 28.4
                assert clip.title == "Epic fail"
                vod = by_type["vod"]
                assert vod.source_id == "vod-1"
                assert vod.duration_seconds == 3723
                assert vod.status == "awaiting_source"
                assert vod.streamer_id == demo_id
                streamer = session.get(Streamer, demo_id)
                assert streamer.twitch_id == "1001"

            # Повторный проход: дублей нет, но Twitch ID уже сохранён (нет запроса users)
            before = len(server.requests)
            second = await discover_twitch(ctx)
            assert second.new_items == 0
            assert second.errors == []
            new_methods = [method for method, _ in server.requests[before:]]
            assert "users" not in new_methods
            assert "clips" in new_methods and "videos" in new_methods
            with ctx.session() as session:
                assert len(session.scalars(select(Stream)).all()) == 2
        finally:
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_discover_twitch_partial_failures_and_missing_configuration(tmp_path):
    async def scenario() -> None:
        server = FakeTwitchServer()
        base_url = await server.start()
        ctx = _make_ctx(tmp_path, base_url)
        try:
            with ctx.session() as session:
                streamer_service.create_streamer(session, "ghost")
                streamer_service.create_streamer(session, "demo")
            server.fail_clips = True
            result = await discover_twitch(ctx)
            assert result.configured is True
            assert result.checked_streamers == 2
            # ghost не найден + у demo упали клипы, но VOD сохранился
            assert any("ghost" in error for error in result.errors)
            assert any("demo (клипы)" in error for error in result.errors)
            assert result.new_items == 1
            with ctx.session() as session:
                streams = list(session.scalars(select(Stream)).all())
                assert [stream.source_id for stream in streams] == ["vod-1"]

            # Ошибка авторизации → понятная ошибка без секретов
            ctx.settings.twitch_client_secret = type(ctx.settings.twitch_client_secret)("wrong-secret")
            failed = await discover_twitch(ctx)
            assert failed.new_items == 0
            assert failed.errors
            assert all("wrong-secret" not in error for error in failed.errors)
        finally:
            ctx.dispose()
            await server.stop()

        # Без настроек Twitch мониторинг не выполняется
        plain_settings = make_settings(tmp_path / "unconfigured")
        ensure_storage_dirs(plain_settings.storage_dir)
        run_migrations(plain_settings.database_url)
        plain_ctx = AppContext.create(plain_settings)
        try:
            unconfigured = await discover_twitch(plain_ctx)
            assert unconfigured.configured is False
            assert unconfigured.errors
        finally:
            plain_ctx.dispose()

    asyncio.run(scenario())


def test_twitch_client_errors_are_russian_and_hide_secret(tmp_path):
    async def scenario() -> None:
        server = FakeTwitchServer()
        base_url = await server.start()
        try:
            client = TwitchClient("test-client", "wrong-secret-value", base_url=base_url)
            try:
                with ctx_raises(TwitchError) as info:
                    await client.get_user_by_login("demo")
                assert "wrong-secret-value" not in str(info.value)
                assert "HTTP 400" in str(info.value)
            finally:
                await client.close()

            client = TwitchClient("test-client", "test-secret", base_url=base_url)
            try:
                assert await client.get_user_by_login("nobody") is None
                assert parse_twitch_duration("3h") == 10800
            finally:
                await client.close()
        finally:
            await server.stop()

    asyncio.run(scenario())


class ctx_raises:
    """Мини-контекстный менеджер для pytest.raises в async-сценариях."""

    def __init__(self, exc_type) -> None:
        self._exc_type = exc_type
        self.value: BaseException | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            raise AssertionError(f"Ожидалось исключение {self._exc_type.__name__}")
        if not issubclass(exc_type, self._exc_type):
            return False
        self.value = exc
        return True
