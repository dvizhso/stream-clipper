"""Тесты Telegram Mini App: проверка initData, API состояния, действия и отправка видео в чат."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select

from app.bot.builder import create_bot
from app.bot.main import configure_mini_app_menu_button
from app.miniapp.auth import MiniAppAccessError, MiniAppAuthError, validate_init_data
from app.miniapp.service import build_state
from app.models import Clip, ClipEvent, Publication
from app.publishing.callback_server import create_callback_app
from app.services.system_service import is_running
from tests.conftest import (
    OWNER_ID,
    STRANGER_ID,
    TEST_BOT_TOKEN,
    make_settings,
    seed_ready_clip,
    seed_verified_streamer,
)
from tests.fake_telegram import FakeTelegramServer
from tests.test_oauth_callback import _make_ctx

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "miniapp" / "static"


def _make_init_data(
    *,
    bot_token: str = TEST_BOT_TOKEN,
    user: dict | None = None,
    auth_date: int | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    """Собирает валидную строку initData по правилам Telegram WebApp."""
    payload: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            user or {"id": OWNER_ID, "first_name": "Владелец", "username": "owner", "language_code": "ru"},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }
    if extra:
        payload.update(extra)
    data_check_string = "\n".join(f"{key}={payload[key]}" for key in sorted(payload))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    payload["hash"] = hmac.new(secret, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(payload)


# ---------------------------------------------------------------------------
# Проверка initData
# ---------------------------------------------------------------------------


def test_init_data_validation_accepts_owner_and_parses_user():
    init_data = _make_init_data(
        user={"id": OWNER_ID, "first_name": "Иван", "last_name": "Петров", "username": "ivan", "language_code": "ru"}
    )
    user = validate_init_data(
        init_data,
        bot_token=TEST_BOT_TOKEN,
        owner_telegram_id=OWNER_ID,
    )
    assert user.id == OWNER_ID
    assert user.first_name == "Иван"
    assert user.username == "ivan"
    assert user.language_code == "ru"


def test_init_data_validation_rejects_tampering_and_foreign_user():
    init_data = _make_init_data()
    tampered = init_data.replace("query_id=", "query_id=x")
    with pytest.raises(MiniAppAuthError):
        validate_init_data(tampered, bot_token=TEST_BOT_TOKEN, owner_telegram_id=OWNER_ID)
    with pytest.raises(MiniAppAuthError):
        validate_init_data(init_data, bot_token=TEST_BOT_TOKEN + "x", owner_telegram_id=OWNER_ID)

    stranger = _make_init_data(user={"id": STRANGER_ID, "first_name": "Чужой"})
    with pytest.raises(MiniAppAccessError) as exc_info:
        validate_init_data(stranger, bot_token=TEST_BOT_TOKEN, owner_telegram_id=OWNER_ID)
    assert exc_info.value.status == 403
    assert "владельцу" in str(exc_info.value)


def test_init_data_validation_rejects_expired_and_missing():
    expired = _make_init_data(auth_date=int(time.time()) - 7200)
    with pytest.raises(MiniAppAuthError, match="устарела"):
        validate_init_data(
            expired,
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=OWNER_ID,
            max_age_seconds=3600,
        )
    future = _make_init_data(auth_date=int(time.time()) + 3600)
    with pytest.raises(MiniAppAuthError):
        validate_init_data(future, bot_token=TEST_BOT_TOKEN, owner_telegram_id=OWNER_ID)

    with pytest.raises(MiniAppAuthError):
        validate_init_data("", bot_token=TEST_BOT_TOKEN, owner_telegram_id=OWNER_ID)

    # Без hash и с дублирующимся полем
    no_hash = _make_init_data().rsplit("&hash=", 1)[0]
    with pytest.raises(MiniAppAuthError):
        validate_init_data(no_hash, bot_token=TEST_BOT_TOKEN, owner_telegram_id=OWNER_ID)
    with pytest.raises(MiniAppAuthError):
        validate_init_data(
            _make_init_data() + "&auth_date=1",
            bot_token=TEST_BOT_TOKEN,
            owner_telegram_id=OWNER_ID,
        )


# ---------------------------------------------------------------------------
# API мини-приложения
# ---------------------------------------------------------------------------


def test_miniapp_pages_assets_and_security_headers(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path)
        try:
            app = create_callback_app(ctx)
            async with TestClient(TestServer(app)) as client:
                for path in ("/app/", "/app"):
                    response = await client.get(path)
                    assert response.status == 200
                    html = await response.text()
                    assert response.headers["Content-Type"].startswith("text/html")
                    assert "Stream Clipper" in html
                    assert "telegram-web-app.js" in html
                    assert "reveal" in html
                    assert 'lang="ru"' in html
                    assert "<video" not in html.lower()
                    assert "/media/" not in html
                    csp = response.headers["Content-Security-Policy"]
                    assert "script-src 'self' https://telegram.org" in csp
                    assert "frame-ancestors" in csp

                css_resp = await client.get("/app/app.css")
                assert css_resp.status == 200
                assert css_resp.headers["Content-Type"].startswith("text/css")
                css = await css_resp.text()
                assert "@keyframes rise" in css
                assert "prefers-reduced-motion" in css
                assert ".enter" in css
                assert "backdrop-filter" in css

                js_resp = await client.get("/app/app.js")
                assert js_resp.status == 200
                js = await js_resp.text()
                assert "X-Telegram-Init-Data" in js
                assert "send-video" in js
                assert "Отправить видео в чат" in js
                assert "<video" not in js.lower()
                assert "/media/" not in js
                assert "file_path" not in js
                assert "video_url" not in js

                # OAuth health не сломан
                health = await client.get("/health")
                assert health.status == 200
                assert await health.json() == {"status": "ok", "service": "stream-clipper"}
        finally:
            ctx.dispose()

    asyncio.run(scenario())


def test_miniapp_state_requires_owner_and_returns_real_data(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path)
        try:
            streamer_id = seed_verified_streamer(ctx, "jynxzi")
            clip_id = seed_ready_clip(ctx, username="jynxzi_alt", score=83, category="funny")
            owner_init = _make_init_data()
            stranger_init = _make_init_data(user={"id": STRANGER_ID, "first_name": "Чужой"})
            app = create_callback_app(ctx)
            async with TestClient(TestServer(app)) as client:
                # Без данных авторизации
                resp = await client.get("/api/miniapp/state")
                assert resp.status == 401
                body = await resp.json()
                assert body["ok"] is False
                assert "авторизации" in body["error"]

                # Неверная подпись
                resp = await client.get("/api/miniapp/state", headers={"X-Telegram-Init-Data": owner_init + "x"})
                assert resp.status == 401

                # Чужой пользователь с валидной подписью
                resp = await client.get("/api/miniapp/state", headers={"X-Telegram-Init-Data": stranger_init})
                assert resp.status == 403
                assert (await resp.json())["ok"] is False

                # Владелец: заголовок X-Telegram-Init-Data
                resp = await client.get(
                    "/api/miniapp/state",
                    headers={"X-Telegram-Init-Data": owner_init},
                )
                assert resp.status == 200
                assert resp.headers["Cache-Control"] == "no-store"
                state = await resp.json()
                assert state["ok"] is True
                assert state["viewer"]["first_name"] == "Владелец"
                assert state["stats"]["streamers_total"] == 2
                assert state["stats"]["clips_total"] == 1
                assert state["stats"]["clips_pending_review"] == 1
                assert state["system"]["is_running"] is True
                assert len(state["clips"]) == 1
                clip = state["clips"][0]
                assert clip["id"] == clip_id
                assert clip["score"] == 83
                assert clip["status"] == "ready_for_review"
                assert clip["status_label"] == "готов к проверке"
                assert clip["has_video"] is True
                assert clip["can_send_video"] is True
                assert clip["can_approve"] is True
                assert clip["can_reject"] is True
                assert clip["is_pending"] is True
                assert "jynxzi_alt" in [s["username"] for s in state["streamers"]]
                assert any(s["id"] == streamer_id and s["has_processing_permission"] for s in state["streamers"])
                # В ответе нет путей к файлам и ссылок на медиа
                serialized = json.dumps(state, ensure_ascii=False)
                assert ".mp4" not in serialized
                assert "/media/" not in serialized
                assert "file_path" not in serialized
                assert "storage" not in serialized

                # Альтернативный заголовок Authorization: tma <initData>
                resp = await client.get(
                    "/api/miniapp/state",
                    headers={"Authorization": f"tma {owner_init}"},
                )
                assert resp.status == 200
        finally:
            ctx.dispose()

    asyncio.run(scenario())


def test_miniapp_send_video_goes_to_chat_and_other_actions(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path)
        try:
            clip_id = seed_ready_clip(ctx, username="jynxzi", score=77)
            second_id = seed_ready_clip(ctx, username="second", score=65)
            failed_id = seed_ready_clip(ctx, username="third", status="failed", with_file=False, score=61)
            owner_init = _make_init_data()
            headers = {"X-Telegram-Init-Data": owner_init}
            sent: list[tuple[Path, str]] = []

            async def sender(path: Path, caption: str) -> None:
                sent.append((Path(path), caption))

            app = create_callback_app(ctx, video_sender=sender)
            async with TestClient(TestServer(app)) as client:
                # 1. Кнопка «Отправить видео в чат» вызывает отправку ботом, а не отдаёт файл
                resp = await client.post(f"/api/miniapp/clips/{clip_id}/send-video", headers=headers)
                assert resp.status == 200
                payload = await resp.json()
                assert payload["ok"] is True
                assert "отправлено в чат" in payload["message"].lower()
                assert len(sent) == 1
                sent_path, caption = sent[0]
                assert sent_path.is_file()
                assert sent_path.suffix == ".mp4"
                assert f"Нарезка #{clip_id}" in caption
                assert "77/100" in caption
                raw = json.dumps(payload, ensure_ascii=False)
                assert ".mp4" not in raw
                assert "/media/" not in raw
                assert "file_path" not in raw
                assert "storage" not in raw
                clip_payload = next(item for item in payload["state"]["clips"] if item["id"] == clip_id)
                assert clip_payload["last_sent_to_chat_at"]
                assert "отправлено в чат" in payload["message"].lower()

                with ctx.session() as session:
                    events = session.scalars(
                        select(ClipEvent).where(
                            ClipEvent.clip_id == clip_id, ClipEvent.action == "miniapp_video_sent"
                        )
                    ).all()
                    assert len(events) == 1

                # 2. Одобрение
                resp = await client.post(f"/api/miniapp/clips/{clip_id}/approve", headers=headers)
                assert resp.status == 200
                payload = await resp.json()
                assert "одобрена" in payload["message"].lower()
                assert "Публикации" in payload["message"]
                with ctx.session() as session:
                    assert session.get(Clip, clip_id).status == "approved"
                    # Одобрение в Mini App не запускает публикацию — нужно отдельное подтверждение
                    assert session.scalars(select(Publication)).all() == []
                    assert is_running(session) is True

                # 3. Отклонение
                resp = await client.post(f"/api/miniapp/clips/{second_id}/reject", headers=headers)
                assert resp.status == 200
                assert "отклонена" in (await resp.json())["message"].lower()
                with ctx.session() as session:
                    assert session.get(Clip, second_id).status == "rejected"

                # 4. Повтор сборки упавшей нарезки
                resp = await client.post(f"/api/miniapp/clips/{failed_id}/retry", headers=headers)
                assert resp.status == 200
                with ctx.session() as session:
                    assert session.get(Clip, failed_id).status == "pending_render"

                # 5. Ошибки действий
                resp = await client.post("/api/miniapp/clips/9999/send-video", headers=headers)
                assert resp.status == 404
                resp = await client.post(f"/api/miniapp/clips/{second_id}/send-video", headers=headers)
                assert resp.status == 409, "у отклонённой нарезки видео не отправляется"
                resp = await client.post(f"/api/miniapp/clips/{failed_id}/approve", headers=headers)
                assert resp.status == 409
                resp = await client.post("/api/miniapp/clips/abc/approve", headers=headers)
                assert resp.status == 400
                resp = await client.post("/api/miniapp/clips/1/approve")
                assert resp.status == 401

                # 6. Пауза и запуск системы
                resp = await client.post("/api/miniapp/system/pause", headers=headers)
                assert resp.status == 200
                assert (await resp.json())["state"]["system"]["is_running"] is False
                with ctx.session() as session:
                    assert is_running(session) is False
                resp = await client.post("/api/miniapp/system/resume", headers=headers)
                assert resp.status == 200
                assert (await resp.json())["state"]["system"]["is_running"] is True
                resp = await client.post("/api/miniapp/system/explode", headers=headers)
                assert resp.status == 404

                # 7. Переключатель отслеживания стримера
                state_resp = await client.get("/api/miniapp/state", headers=headers)
                assert state_resp.status == 200
                state = await state_resp.json()
                streamer = next(item for item in state["streamers"] if item["username"] == "jynxzi")
                resp = await client.post(
                    f"/api/miniapp/streamers/{streamer['id']}/tracking",
                    headers=headers,
                    json={"enabled": False},
                )
                assert resp.status == 200
                payload = await resp.json()
                assert "выключено" in payload["message"]
                updated = next(item for item in payload["state"]["streamers"] if item["id"] == streamer["id"])
                assert updated["tracking_enabled"] is False
                resp = await client.post(
                    f"/api/miniapp/streamers/{streamer['id']}/tracking",
                    headers=headers,
                    json={"enabled": "yes"},
                )
                assert resp.status == 400
                resp = await client.post(
                    "/api/miniapp/streamers/9999/tracking", headers=headers, json={"enabled": True}
                )
                assert resp.status == 404
        finally:
            ctx.dispose()

    asyncio.run(scenario())


def test_miniapp_send_video_handles_missing_sender_and_sender_failure(tmp_path):
    async def scenario() -> None:
        ctx = _make_ctx(tmp_path)
        try:
            clip_id = seed_ready_clip(ctx, username="jynxzi", with_file=False)
            headers = {"X-Telegram-Init-Data": _make_init_data()}

            async def dummy_sender(path: Path, caption: str) -> None:
                raise AssertionError("отправка не должна вызываться для нарезки без файла")

            # Нарезка без файла
            async with TestClient(TestServer(create_callback_app(ctx, video_sender=dummy_sender))) as client:
                resp = await client.post(f"/api/miniapp/clips/{clip_id}/send-video", headers=headers)
                assert resp.status == 409
                assert "ещё не готово" in (await resp.json())["error"]

            # Сервер запущен без подключения к боту
            ready_id = seed_ready_clip(ctx, username="second", score=70)
            async with TestClient(TestServer(create_callback_app(ctx))) as client:
                resp = await client.post(f"/api/miniapp/clips/{ready_id}/send-video", headers=headers)
                assert resp.status == 503
                assert "недоступна" in (await resp.json())["error"]

            # Ошибка Telegram при отправке
            async def failing_sender(path: Path, caption: str) -> None:
                raise RuntimeError("telegram is down")

            async with TestClient(TestServer(create_callback_app(ctx, video_sender=failing_sender))) as client:
                resp = await client.post(f"/api/miniapp/clips/{ready_id}/send-video", headers=headers)
                assert resp.status == 502
                assert "Не удалось отправить видео" in (await resp.json())["error"]
        finally:
            ctx.dispose()

    asyncio.run(scenario())


def test_build_state_handles_empty_database(tmp_path):
    ctx = _make_ctx(tmp_path)
    try:
        state = build_state(ctx)
        assert state["stats"]["streamers_total"] == 0
        assert state["clips"] == []
        assert state["streamers"] == []
        assert state["publications"] == []
        assert state["accounts"] == []
        assert state["system"]["is_running"] is True
        assert [item["key"] for item in state["connections"]] == ["twitch", "tiktok", "instagram", "youtube"]
        assert all(item["configured"] is False for item in state["connections"])
        assert len(state["settings"]) > 0
        assert "file_path" not in json.dumps(state, ensure_ascii=False)
    finally:
        ctx.dispose()


def test_mini_app_menu_button_uses_web_app_url(tmp_path):
    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()
        settings = make_settings(
            tmp_path,
            telegram_api_base_url=base_url,
            mini_app_url="https://clips.example.com",
        )
        bot = create_bot(settings)
        assert settings.mini_app_entry_url == "https://clips.example.com/app/"
        try:
            assert await configure_mini_app_menu_button(bot, settings) is True
            assert len(server.menu_buttons) == 1
            menu_button = json.loads(server.menu_buttons[0]["menu_button"])
            assert menu_button["type"] == "web_app"
            assert menu_button["web_app"]["url"] == "https://clips.example.com/app/"
            assert "Панель" in menu_button["text"]

            # Без MINI_APP_URL кнопка не настраивается и лишних методов не отправляется
            plain = make_settings(tmp_path, telegram_api_base_url=base_url)
            assert await configure_mini_app_menu_button(bot, plain) is False
            assert len(server.menu_buttons) == 1
            assert server.unknown_methods == []
        finally:
            await bot.session.close()
            await server.stop()

    asyncio.run(scenario())


def test_static_files_do_not_reference_media_streaming():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for source in (html, js):
        assert "/media/" not in source
        assert "<video" not in source.lower()
        assert "<audio" not in source.lower()
    assert ".mp4" not in js
    assert "file_path" not in js
    assert "prefers-reduced-motion" in css
    assert "Отправить видео в чат" in js
