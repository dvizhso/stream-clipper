"""Локальный HTTP-сервер: OAuth-callback TikTok/Instagram/YouTube и отдача Reels.

Сервер работает в том же event loop, что и бот. Он не является публичным по
умолчанию (127.0.0.1) и отдаёт только файлы из storage/exports.
"""

from __future__ import annotations

import logging
import re
from html import escape
from pathlib import Path

from aiohttp import web

from app.context import AppContext
from app.services.oauth_service import OAuthError, complete_authorization

logger = logging.getLogger(__name__)

_FILE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CHUNK = 64 * 1024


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


def create_callback_app(ctx: AppContext) -> web.Application:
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

    app.router.add_get("/health", health)
    app.router.add_get("/tiktok/callback", tiktok_callback)
    app.router.add_get("/instagram/callback", instagram_callback)
    app.router.add_get("/youtube/callback", youtube_callback)
    # add_get в aiohttp автоматически регистрирует и HEAD для того же обработчика
    app.router.add_get("/media/{filename}", media)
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


async def start_callback_server(ctx: AppContext) -> web.AppRunner | None:
    """Запускает HTTP-сервер. При занятом порте бот продолжает работу без него."""
    settings = ctx.settings
    app = create_callback_app(ctx)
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
        "OAuth callback server запущен: http://%s:%s",
        settings.oauth_callback_host,
        settings.oauth_callback_port,
    )
    return runner
