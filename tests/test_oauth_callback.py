"""Тесты OAuth-подключения TikTok/Instagram и локального callback/media-сервера."""

from __future__ import annotations

import asyncio
import socket
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.context import AppContext
from app.models import OAuthState, SocialAccount
from app.models.base import utcnow
from app.publishing.callback_server import start_callback_server
from app.publishing.tokens import decrypt_json
from app.services.migrations import run_migrations
from app.services.oauth_service import (
    OAuthError,
    complete_authorization,
    consume_state,
    create_authorization_url,
)
from app.utils.logging import configure_logging, ensure_storage_dirs
from tests.conftest import make_settings
from tests.test_publishing import FakeInstagramServer, FakeTikTokServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_ctx(tmp_path: Path, **overrides) -> AppContext:
    settings = make_settings(tmp_path, **overrides)
    ensure_storage_dirs(settings.storage_dir)
    configure_logging(settings.storage_dir, "WARNING")
    run_migrations(settings.database_url)
    return AppContext.create(settings)


def _state_from_url(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


def _is_in_future(value) -> bool:
    """SQLite возвращает даты без tzinfo — считаем их UTC."""
    from datetime import timezone

    if value is None:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value > utcnow()


def test_oauth_state_is_one_time_and_expires(tmp_path):
    ctx = _make_ctx(
        tmp_path,
        token_encryption_key=Fernet.generate_key().decode("ascii"),
        tiktok_client_key="test-key",
        tiktok_client_secret="test-secret",
        tiktok_redirect_uri="http://127.0.0.1:8080/tiktok/callback",
    )
    try:
        with ctx.session() as session:
            url = create_authorization_url(ctx.settings, session, "tiktok")
            parsed = urlparse(url)
            assert url.startswith("https://www.tiktok.com/v2/auth/authorize/?")
            query = parse_qs(parsed.query)
            assert query["client_key"] == ["test-key"]
            assert query["response_type"] == ["code"]
            assert query["redirect_uri"] == ["http://127.0.0.1:8080/tiktok/callback"]
            assert "video.publish" in query["scope"][0]
            state = query["state"][0]
            assert len(state) >= 20

            assert consume_state(session, "tiktok", state) is True
            # Повторное использование того же state невозможно
            assert consume_state(session, "tiktok", state) is False

            # state другой платформы не подходит
            url2 = create_authorization_url(ctx.settings, session, "tiktok")
            state2 = _state_from_url(url2)
            assert consume_state(session, "instagram", state2) is False
            assert consume_state(session, "tiktok", state2) is True

            # Просроченный state отклоняется
            session.add(
                OAuthState(platform="tiktok", state="expired-state", expires_at=utcnow() - timedelta(minutes=1))
            )
            session.flush()
            assert consume_state(session, "tiktok", "expired-state") is False
            assert session.scalar(select(OAuthState).where(OAuthState.state == "expired-state")) is None

            # Пустой state
            assert consume_state(session, "tiktok", "") is False

            # Неизвестная платформа
            with pytest.raises(OAuthError, match="Неизвестная платформа"):
                create_authorization_url(ctx.settings, session, "facebook")

        unconfigured = _make_ctx(tmp_path / "unconfigured")
        try:
            with unconfigured.session() as session:
                with pytest.raises(OAuthError, match="TikTok не настроен"):
                    create_authorization_url(unconfigured.settings, session, "tiktok")
                with pytest.raises(OAuthError, match="Instagram не настроен"):
                    create_authorization_url(unconfigured.settings, session, "instagram")
        finally:
            unconfigured.dispose()
    finally:
        ctx.dispose()


def test_oauth_callbacks_and_media_server_end_to_end(tmp_path):
    async def scenario() -> None:
        tiktok = FakeTikTokServer()
        tiktok_url = await tiktok.start()
        instagram = FakeInstagramServer()
        instagram_url = await instagram.start()
        port = _free_port()
        ctx = _make_ctx(
            tmp_path,
            token_encryption_key=Fernet.generate_key().decode("ascii"),
            oauth_callback_host="127.0.0.1",
            oauth_callback_port=port,
            tiktok_client_key="test-key",
            tiktok_client_secret="test-secret",
            tiktok_api_base_url=tiktok_url,
            tiktok_redirect_uri=f"http://127.0.0.1:{port}/tiktok/callback",
            instagram_app_id="ig-app",
            instagram_app_secret="ig-secret",
            instagram_api_base_url=instagram_url,
            instagram_redirect_uri=f"http://127.0.0.1:{port}/instagram/callback",
        )
        runner = await start_callback_server(ctx)
        assert runner is not None, "callback-сервер должен запуститься на свободном порту"
        base = f"http://127.0.0.1:{port}"
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as http:
                # health
                async with http.get(f"{base}/health") as response:
                    assert response.status == 200
                    assert await response.json() == {"status": "ok", "service": "stream-clipper"}

                # --- TikTok: неверный state ---
                async with http.get(f"{base}/tiktok/callback?code=good-code&state=wrong") as response:
                    assert response.status == 400
                    body = await response.text()
                    assert "Не удалось подключить аккаунт" in body
                with ctx.session() as session:
                    assert session.scalar(select(SocialAccount)) is None

                # --- TikTok: успешное подключение ---
                with ctx.session() as session:
                    auth_url = create_authorization_url(ctx.settings, session, "tiktok")
                    state = _state_from_url(auth_url)
                    assert f"redirect_uri=http%3A%2F%2F127.0.0.1%3A{port}" in auth_url

                async with http.get(f"{base}/tiktok/callback", params={"code": "good-code", "state": state}) as response:
                    assert response.status == 200
                    body = await response.text()
                    assert "успешно подключён" in body
                    assert "demo_creator" in body
                    assert "TikTok" in body
                assert tiktok.token_requests[-1]["code"] == "good-code"
                assert tiktok.token_requests[-1]["grant_type"] == "authorization_code"

                with ctx.session() as session:
                    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == "tiktok"))
                    assert account is not None
                    assert account.connection_status == "connected"
                    assert account.account_name == "demo_creator"
                    assert account.external_account_id == "open-123"
                    assert _is_in_future(account.token_expires_at)
                    stored = account.encrypted_tokens or ""
                    assert "tok-tiktok-access" not in stored
                    assert "tok-tiktok-refresh" not in stored
                    tokens = decrypt_json(ctx.settings, stored)
                    assert tokens["access_token"] == "tok-tiktok-access"
                    assert tokens["refresh_token"] == "tok-tiktok-refresh"
                    assert tokens["open_id"] == "open-123"
                    # state удалён после использования
                    assert session.scalars(select(OAuthState)).all() == []

                # Повторная ссылка с тем же state отклоняется
                async with http.get(f"{base}/tiktok/callback", params={"code": "good-code", "state": state}) as response:
                    assert response.status == 400
                    assert "устарела или уже использована" in await response.text()

                # Ошибка от платформы
                async with http.get(
                    f"{base}/tiktok/callback",
                    params={"error": "access_denied", "error_description": "user_denied"},
                ) as response:
                    assert response.status == 400
                    body = await response.text()
                    assert "access_denied" in body and "user_denied" in body

                # --- TikTok: платформа отклонила код ---
                with ctx.session() as session:
                    state_bad = _state_from_url(create_authorization_url(ctx.settings, session, "tiktok"))
                async with http.get(f"{base}/tiktok/callback", params={"code": "bad-code", "state": state_bad}) as response:
                    assert response.status == 400
                    body = await response.text()
                    assert "code expired" in body
                    assert "tok-tiktok-access" not in body

                # --- Instagram: успешное подключение ---
                with ctx.session() as session:
                    ig_url = create_authorization_url(ctx.settings, session, "instagram")
                    assert ig_url.startswith("https://www.facebook.com/v21.0/dialog/oauth?")
                    ig_state = _state_from_url(ig_url)
                async with http.get(f"{base}/instagram/callback", params={"code": "ig-code", "state": ig_state}) as response:
                    assert response.status == 200
                    body = await response.text()
                    assert "demo.ig" in body
                    assert "Instagram" in body
                with ctx.session() as session:
                    account = session.scalar(select(SocialAccount).where(SocialAccount.platform == "instagram"))
                    assert account is not None
                    assert account.connection_status == "connected"
                    assert account.account_name == "demo.ig"
                    assert account.external_account_id == "17841400000000001"
                    assert "page-token-1" not in (account.encrypted_tokens or "")
                    tokens = decrypt_json(ctx.settings, account.encrypted_tokens or "")
                    assert tokens["page_access_token"] == "page-token-1"
                    assert tokens["user_access_token"] == "long-user-token"
                    assert _is_in_future(account.token_expires_at)

                # --- Instagram: неверный код ---
                with ctx.session() as session:
                    ig_state_bad = _state_from_url(create_authorization_url(ctx.settings, session, "instagram"))
                async with http.get(f"{base}/instagram/callback", params={"code": "bad", "state": ig_state_bad}) as response:
                    assert response.status == 400
                    assert "bad code" in await response.text()

                # --- Отдача видео для Instagram Reels (Range/HEAD) ---
                exports = ctx.settings.storage_dir / "exports"
                exports.mkdir(parents=True, exist_ok=True)
                content = b"0123456789" * 100
                (exports / "clip_1.mp4").write_bytes(content)
                (ctx.settings.storage_dir / "temporary").mkdir(parents=True, exist_ok=True)
                (ctx.settings.storage_dir / "temporary" / "secret.mp4").write_bytes(b"secret")

                async with http.get(f"{base}/media/clip_1.mp4") as response:
                    assert response.status == 200
                    assert response.headers["Content-Type"] == "video/mp4"
                    assert response.headers["Accept-Ranges"] == "bytes"
                    assert int(response.headers["Content-Length"]) == len(content)
                    assert await response.read() == content

                async with http.get(f"{base}/media/clip_1.mp4", headers={"Range": "bytes=10-19"}) as response:
                    assert response.status == 206
                    assert response.headers["Content-Range"] == f"bytes 10-19/{len(content)}"
                    assert await response.read() == content[10:20]

                async with http.get(f"{base}/media/clip_1.mp4", headers={"Range": "bytes=-5"}) as response:
                    assert response.status == 206
                    assert response.headers["Content-Range"] == f"bytes {len(content) - 5}-{len(content) - 1}/{len(content)}"
                    assert await response.read() == content[-5:]

                async with http.get(f"{base}/media/clip_1.mp4", headers={"Range": "bytes=0-"}) as response:
                    assert response.status == 206
                    assert await response.read() == content

                async with http.head(f"{base}/media/clip_1.mp4") as response:
                    assert response.status == 200
                    assert int(response.headers["Content-Length"]) == len(content)
                    assert await response.read() == b""

                async with http.get(f"{base}/media/clip_1.mp4", headers={"Range": "bytes=5000-6000"}) as response:
                    assert response.status == 416

                async with http.get(f"{base}/media/missing.mp4") as response:
                    assert response.status == 404

                async with http.get(f"{base}/media/secret.mp4") as response:
                    assert response.status == 404, "файлы вне storage/exports не отдаются"

                async with http.get(f"{base}/media/..%2F..%2Ftest.db") as response:
                    assert response.status == 404
        finally:
            await runner.cleanup()
            ctx.dispose()
            await tiktok.stop()
            await instagram.stop()

    asyncio.run(scenario())


def test_complete_authorization_requires_code(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(
            tmp_path,
            token_encryption_key=Fernet.generate_key().decode("ascii"),
            tiktok_client_key="test-key",
            tiktok_client_secret="test-secret",
            tiktok_redirect_uri="http://127.0.0.1:8080/tiktok/callback",
        )
        try:
            with ctx.session() as session:
                state = _state_from_url(create_authorization_url(ctx.settings, session, "tiktok"))
            with pytest.raises(OAuthError, match="не передала код"):
                await complete_authorization(ctx, "tiktok", code="", state=state)
            # state израсходован даже при ошибке — нужна новая ссылка
            with ctx.session() as session:
                assert session.scalars(select(OAuthState)).all() == []
            with pytest.raises(OAuthError, match="устарела или уже использована"):
                await complete_authorization(ctx, "tiktok", code="good-code", state=state)
        finally:
            ctx.dispose()

    asyncio.run(scenario())
