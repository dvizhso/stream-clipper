"""Локальный HTTP-сервер: OAuth-callback TikTok/Instagram/YouTube и отдача Reels.

Сервер работает в том же event loop, что и бот. Он не является публичным по
умолчанию (127.0.0.1) и отдаёт только файлы из storage/exports.
"""

from __future__ import annotations

import logging
import re
from html import escape
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import web

from app.context import AppContext
from app.miniapp import service as miniapp_service
from app.miniapp.auth import MiniAppAuthError, validate_init_data
from app.services.oauth_service import OAuthError, complete_authorization

logger = logging.getLogger(__name__)

_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CHUNK = 64 * 1024

_MINAPP_STATIC_DIR = Path(__file__).resolve().parent.parent / "miniapp" / "static"
_MINAPP_ASSETS: dict[str, str] = {
    "index.html": "text/html",
    "app.css": "text/css",
    "app.js": "application/javascript",
}
_MINAPP_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://telegram.org; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self' data:; "
    "frame-ancestors 'self' https://telegram.org https://web.telegram.org https://*.telegram.org; "
    "base-uri 'none'; "
    "form-action 'none'"
)


def _miniapp_json(payload: dict[str, Any], *, status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def _serve_miniapp_asset(name: str) -> web.Response:
    path = _MINAPP_STATIC_DIR / name
    if not path.is_file():
        raise web.HTTPNotFound()
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
    if name == "index.html":
        headers["Content-Security-Policy"] = _MINAPP_CSP
        headers["Referrer-Policy"] = "no-referrer"
    return web.Response(
        text=path.read_text(encoding="utf-8"),
        content_type=_MINAPP_ASSETS[name],
        charset="utf-8",
        headers=headers,
    )


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        "<style>body{font-family:system-ui,Arial,sans-serif;max-width:560px;margin:48px auto;"
        "padding:0 20px;line-height:1.5;color:#1f2937}h1{font-size:22px}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}</body></html>"
    )


_PLATFORM_LABELS = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube"}


def _success_page(platform: str, account_name: str) -> str:
    label = _PLATFORM_LABELS.get(platform, platform)
    body = (
        f"<p>Аккаунт <b>{escape(label)}</b> успешно подключён"
        f"{': ' + escape(account_name) if account_name else ''}.</p>"
        "<p>Теперь можно закрыть эту вкладку и вернуться в Telegram — в разделе "
        "«📤 Публикации» аккаунт уже отображается подключённым.</p>"
    )
    return _page("Аккаунт подключён", body)


def _error_page(message: str) -> str:
    body = (
        f"<p>Не удалось подключить аккаунт: {escape(message)}</p>"
        "<p>Вернитесь в Telegram, проверьте настройки и попробуйте подключить аккаунт ещё раз.</p>"
    )
    return _page("Ошибка подключения", body)


def create_callback_app(
    ctx: AppContext,
    *,
    video_sender: "miniapp_service.VideoSender | None" = None,
) -> web.Application:
    app = web.Application()

    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "stream-clipper"})

    async def tiktok_callback(request: web.Request) -> web.Response:
        return await _handle_callback(ctx, "tiktok", request)

    async def instagram_callback(request: web.Request) -> web.Response:
        return await _handle_callback(ctx, "instagram", request)

    async def youtube_callback(request: web.Request) -> web.Response:
        return await _handle_callback(ctx, "youtube", request)

    async def media(request: web.Request) -> web.StreamResponse:
        return await _serve_export(ctx, request)

    # ------------------------------------------------------------------
    # Telegram Mini App: страница, статика и API только для владельца
    # ------------------------------------------------------------------

    async def miniapp_page(_request: web.Request) -> web.Response:
        return _serve_miniapp_asset("index.html")

    async def miniapp_css(_request: web.Request) -> web.Response:
        return _serve_miniapp_asset("app.css")

    async def miniapp_js(_request: web.Request) -> web.Response:
        return _serve_miniapp_asset("app.js")

    def authorize(request: web.Request):
        init_data = (request.headers.get("X-Telegram-Init-Data") or "").strip()
        if not init_data:
            authorization = request.headers.get("Authorization") or ""
            if authorization.lower().startswith("tma "):
                init_data = authorization[4:].strip()
        return validate_init_data(
            init_data,
            bot_token=ctx.settings.bot_token.get_secret_value(),
            owner_telegram_id=ctx.settings.owner_telegram_id,
            max_age_seconds=ctx.settings.mini_app_auth_max_age_seconds,
        )

    async def run_api(
        request: web.Request,
        action: Callable[[], Awaitable[dict[str, Any]]],
    ) -> web.Response:
        try:
            user = authorize(request)
            result = await action()
            state = miniapp_service.build_state(ctx)
            state["viewer"] = user.as_dict()
            payload: dict[str, Any] = {
                "ok": True,
                "message": result.get("message", ""),
                "state": state,
            }
            return _miniapp_json(payload)
        except MiniAppAuthError as exc:
            logger.warning("Mini App auth rejected: %s", exc)
            return _miniapp_json({"ok": False, "error": str(exc)}, status=exc.status)
        except miniapp_service.MiniAppActionError as exc:
            return _miniapp_json({"ok": False, "error": exc.message}, status=exc.status)

    def clip_id_from(request: web.Request) -> int:
        raw = request.match_info.get("clip_id", "")
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise miniapp_service.MiniAppActionError("Некорректный идентификатор нарезки.") from exc
        if value <= 0:
            raise miniapp_service.MiniAppActionError("Некорректный идентификатор нарезки.")
        return value

    async def miniapp_state(request: web.Request) -> web.Response:
        try:
            user = authorize(request)
        except MiniAppAuthError as exc:
            logger.warning("Mini App auth rejected: %s", exc)
            return _miniapp_json({"ok": False, "error": str(exc)}, status=exc.status)
        payload = miniapp_service.build_state(ctx)
        payload["ok"] = True
        payload["viewer"] = user.as_dict()
        return _miniapp_json(payload)

    async def miniapp_send_video(request: web.Request) -> web.Response:
        async def action() -> dict[str, Any]:
            clip_id = clip_id_from(request)
            return await miniapp_service.send_clip_video_to_chat(ctx, clip_id, video_sender)

        return await run_api(request, action)

    async def miniapp_approve(request: web.Request) -> web.Response:
        async def action() -> dict[str, Any]:
            return miniapp_service.approve_clip(ctx, clip_id_from(request))

        return await run_api(request, action)

    async def miniapp_reject(request: web.Request) -> web.Response:
        async def action() -> dict[str, Any]:
            return miniapp_service.reject_clip(ctx, clip_id_from(request))

        return await run_api(request, action)

    async def miniapp_retry(request: web.Request) -> web.Response:
        async def action() -> dict[str, Any]:
            return miniapp_service.retry_clip(ctx, clip_id_from(request))

        return await run_api(request, action)

    async def miniapp_system(request: web.Request) -> web.Response:
        action_name = request.match_info.get("action", "")
        mapping = {"pause": False, "resume": True}
        if action_name not in mapping:
            return _miniapp_json({"ok": False, "error": "Неизвестное действие системы."}, status=404)

        async def action() -> dict[str, Any]:
            return miniapp_service.set_system_running(ctx, mapping[action_name])

        return await run_api(request, action)

    async def miniapp_tracking(request: web.Request) -> web.Response:
        async def action() -> dict[str, Any]:
            try:
                body = await request.json()
            except Exception as exc:  # noqa: BLE001
                raise miniapp_service.MiniAppActionError(
                    "Ожидается JSON с полем enabled (true или false)."
                ) from exc
            if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
                raise miniapp_service.MiniAppActionError("Поле enabled должно быть true или false.")
            return miniapp_service.set_streamer_tracking(
                ctx, request.match_info.get("streamer_id", ""), body["enabled"]
            )

        return await run_api(request, action)

    app.router.add_get("/health", health)
    app.router.add_get("/tiktok/callback", tiktok_callback)
    app.router.add_get("/instagram/callback", instagram_callback)
    app.router.add_get("/youtube/callback", youtube_callback)
    # add_get в aiohttp автоматически регистрирует и HEAD для того же обработчика
    app.router.add_get("/media/{filename}", media)

    # Telegram Mini App
    app.router.add_get("/app", miniapp_page)
    app.router.add_get("/app/", miniapp_page)
    app.router.add_get("/app/app.css", miniapp_css)
    app.router.add_get("/app/app.js", miniapp_js)
    app.router.add_get("/api/miniapp/state", miniapp_state)
    app.router.add_post("/api/miniapp/clips/{clip_id}/send-video", miniapp_send_video)
    app.router.add_post("/api/miniapp/clips/{clip_id}/approve", miniapp_approve)
    app.router.add_post("/api/miniapp/clips/{clip_id}/reject", miniapp_reject)
    app.router.add_post("/api/miniapp/clips/{clip_id}/retry", miniapp_retry)
    app.router.add_post("/api/miniapp/system/{action}", miniapp_system)
    app.router.add_post("/api/miniapp/streamers/{streamer_id}/tracking", miniapp_tracking)
    return app


async def _handle_callback(ctx: AppContext, platform: str, request: web.Request) -> web.Response:
    error = request.query.get("error")
    error_description = request.query.get("error_description") or request.query.get("error_reason")
    if error:
        message = f"платформа вернула ошибку «{error}»"
        if error_description:
            message += f": {error_description}"
        logger.warning("OAuth callback error for %s: %s", platform, message)
        return web.Response(
            text=_error_page(message),
            status=400,
            content_type="text/html",
        )
    code = request.query.get("code") or ""
    state = request.query.get("state") or ""
    try:
        account_name = await complete_authorization(ctx, platform, code=code, state=state)
    except OAuthError as exc:
        logger.warning("OAuth connection failed for %s: %s", platform, exc)
        return web.Response(text=_error_page(str(exc)), status=400, content_type="text/html")
    except Exception:  # noqa: BLE001
        logger.exception("Unexpected OAuth callback error for %s", platform)
        return web.Response(
            text=_error_page("внутренняя ошибка сервера. Подробности — в логе приложения."),
            status=500,
            content_type="text/html",
        )
    logger.info("OAuth account connected: platform=%s", platform)
    return web.Response(text=_success_page(platform, account_name), status=200, content_type="text/html")


async def _serve_export(ctx: AppContext, request: web.Request) -> web.StreamResponse:
    """Отдаёт готовый MP4 из storage/exports с поддержкой Range (нужно Instagram)."""
    filename = request.match_info.get("filename", "")
    if not _FILE_RE.match(filename) or ".." in filename:
        raise web.HTTPNotFound()
    exports_dir = (ctx.settings.storage_dir / "exports").resolve()
    path = (exports_dir / filename).resolve()
    if exports_dir not in path.parents or not path.is_file():
        raise web.HTTPNotFound()
    size = path.stat().st_size
    start, end = 0, size - 1
    status = 200
    range_header = request.headers.get("Range")
    if range_header:
        match = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
        if match and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                length = int(match.group(2))
                start = max(0, size - length)
                end = size - 1
            if start >= size or end < start:
                raise web.HTTPRequestRangeNotSatisfiable()
            end = min(end, size - 1)
            status = 206
        else:
            raise web.HTTPRequestRangeNotSatisfiable()

    response = web.StreamResponse(
        status=status,
        headers={
            "Content-Type": "video/mp4",
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "Cache-Control": "no-store",
        },
    )
    if status == 206:
        response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if request.method == "HEAD":
        await response.prepare(request)
        await response.write_eof()
        return response
    await response.prepare(request)
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = handle.read(min(_CHUNK, remaining))
            if not chunk:
                break
            await response.write(chunk)
            remaining -= len(chunk)
    await response.write_eof()
    return response


async def start_callback_server(
    ctx: AppContext,
    *,
    video_sender: "miniapp_service.VideoSender | None" = None,
) -> web.AppRunner | None:
    """Запускает HTTP-сервер. При занятом порте бот продолжает работу без него."""
    settings = ctx.settings
    app = create_callback_app(ctx, video_sender=video_sender)
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        site = web.TCPSite(runner, settings.oauth_callback_host, settings.oauth_callback_port)
        await site.start()
    except OSError as exc:
        logger.warning(
            "OAuth callback server не запущен на %s:%s (%s). Подключение TikTok/Instagram/YouTube "
            "и отдача видео для Instagram будут недоступны, пока порт занят.",
            settings.oauth_callback_host,
            settings.oauth_callback_port,
            exc,
        )
        await runner.cleanup()
        return None
    logger.info(
        "OAuth callback server запущен: http://%s:%s (Mini App: /app/)",
        settings.oauth_callback_host,
        settings.oauth_callback_port,
    )
    return runner
