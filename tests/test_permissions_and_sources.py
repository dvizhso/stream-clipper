"""Тесты прав на контент и приёма видео (загрузка, incoming, защита URL)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.models import Stream, Streamer
from app.services import source_service, streamer_service
from app.services.source_service import SourceError
from app.services.streamer_service import StreamerError

FAKE_VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"fake video content" * 64


def _verified_streamer(session, username: str = "demo") -> Streamer:
    streamer = streamer_service.create_streamer(session, username)
    streamer_service.set_permission_source(session, streamer, "Письменное разрешение автора от 01.01.2026")
    streamer_service.toggle_editing_allowed(session, streamer)
    streamer_service.toggle_redistribution_allowed(session, streamer)
    streamer_service.verify_permission(session, streamer)
    return streamer


def test_permission_lifecycle_requires_source_and_both_flags(ctx):
    with ctx.session() as session:
        streamer = streamer_service.create_streamer(session, "@Some_Streamer ")
        assert streamer.username == "some_streamer"
        assert streamer.permission_status == "unknown"
        assert not streamer_service.has_processing_permission(streamer)

        # Без источника подтвердить нельзя
        streamer_service.toggle_editing_allowed(session, streamer)
        streamer_service.toggle_redistribution_allowed(session, streamer)
        with pytest.raises(StreamerError):
            streamer_service.verify_permission(session, streamer)
        assert streamer.permission_status == "unknown" or streamer.permission_status == "pending"

        # Источник задан, но не хватает одного из разрешений
        streamer2 = streamer_service.create_streamer(session, "second")
        streamer_service.set_permission_source(session, streamer2, "Договор №1")
        streamer_service.toggle_editing_allowed(session, streamer2)
        with pytest.raises(StreamerError):
            streamer_service.verify_permission(session, streamer2)

        # Полный набор — права подтверждены
        streamer_service.toggle_redistribution_allowed(session, streamer2)
        streamer_service.verify_permission(session, streamer2)
        assert streamer2.permission_status == "verified"
        assert streamer2.permission_verified_at is not None
        assert streamer_service.has_processing_permission(streamer2)

        # Изменение основания сбрасывает подтверждение
        streamer_service.set_permission_source(session, streamer2, "Договор №2")
        assert streamer2.permission_status == "pending"
        assert not streamer_service.has_processing_permission(streamer2)

        # Снятие флага распространения тоже сбрасывает подтверждение
        streamer_service.verify_permission(session, streamer2)
        assert streamer_service.has_processing_permission(streamer2)
        streamer_service.toggle_redistribution_allowed(session, streamer2)
        assert streamer2.permission_status == "pending"
        assert not streamer_service.has_processing_permission(streamer2)

        # Отклонение запрещает обработку
        streamer_service.reject_permission(session, streamer2)
        assert streamer2.permission_status == "rejected"
        assert streamer2.editing_allowed is False
        assert streamer2.redistribution_allowed is False
        assert streamer_service.has_processing_permission(streamer2) is False


def test_streamer_validation_and_duplicates(ctx):
    with ctx.session() as session:
        streamer_service.create_streamer(session, "demo")
        with pytest.raises(StreamerError):
            streamer_service.create_streamer(session, "DEMO")
        with pytest.raises(StreamerError):
            streamer_service.create_streamer(session, "a")
        with pytest.raises(StreamerError):
            streamer_service.create_streamer(session, "плохое имя!")
        with pytest.raises(StreamerError):
            streamer_service.set_permission_source(session, streamer_service.get_streamer_by_username(session, "demo"), "   ")


def test_ingest_file_requires_verified_permission(ctx, tmp_path):
    fake_video = tmp_path / "video.mp4"
    fake_video.write_bytes(FAKE_VIDEO_BYTES)

    with ctx.session() as session:
        unverified = streamer_service.create_streamer(session, "noperms")
        unverified_id = unverified.id

    with pytest.raises(SourceError, match="не подтверждены права"):
        source_service.ingest_file(ctx, unverified_id, fake_video, original_name="video.mp4")

    with ctx.session() as session:
        verified = _verified_streamer(session, "allowed")
        verified_id = verified.id

    # Неподдерживаемый формат
    bad_file = tmp_path / "document.txt"
    bad_file.write_bytes(b"hello")
    with pytest.raises(SourceError, match="не поддерживается"):
        source_service.ingest_file(ctx, verified_id, bad_file, original_name="document.txt")

    # Пустой файл
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(SourceError, match="пустой"):
        source_service.ingest_file(ctx, verified_id, empty, original_name="empty.mp4")

    # Корректная загрузка
    stream_id = source_service.ingest_file(
        ctx, verified_id, fake_video, original_name="video.mp4", title="Мой стрим", move=False
    )
    assert fake_video.exists(), "при move=False исходный файл остаётся на месте"
    with ctx.session() as session:
        stream = session.get(Stream, stream_id)
        assert stream is not None
        assert stream.status == "pending_analysis"
        assert stream.streamer_id == verified_id
        assert stream.title == "Мой стрим"
        assert stream.source_path and stream.source_path.startswith("sources/")
        assert (ctx.settings.storage_dir / stream.source_path).is_file()
        assert stream.source_id.startswith("upload:")


def test_incoming_scan_accepts_valid_and_moves_rejected(ctx):
    incoming = ctx.settings.storage_dir / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)

    with ctx.session() as session:
        _verified_streamer(session, "good")
        streamer_service.create_streamer(session, "badperm")

    (incoming / "good__Лучший_момент.mp4").write_bytes(FAKE_VIDEO_BYTES)
    (incoming / "badperm__Нельзя.mp4").write_bytes(FAKE_VIDEO_BYTES)
    (incoming / "unknown__Видео.mp4").write_bytes(FAKE_VIDEO_BYTES)
    (incoming / "без_разделителя.mp4").write_bytes(FAKE_VIDEO_BYTES)
    (incoming / "readme.txt").write_text("не трогать", encoding="utf-8")
    (incoming / "hidden.mp4.part").write_bytes(b"partial")

    assert source_service.parse_incoming_filename("good__Лучший_момент.mp4") == ("good", "Лучший момент")
    assert source_service.parse_incoming_filename("plain.mp4") == (None, "plain")

    outcomes = source_service.scan_incoming(ctx)
    by_name = {item.filename: item for item in outcomes}
    assert set(by_name) == {
        "good__Лучший_момент.mp4",
        "badperm__Нельзя.mp4",
        "unknown__Видео.mp4",
        "без_разделителя.mp4",
    }
    assert by_name["good__Лучший_момент.mp4"].ok is True
    assert by_name["badperm__Нельзя.mp4"].ok is False
    assert "не подтверждены права" in by_name["badperm__Нельзя.mp4"].message
    assert by_name["unknown__Видео.mp4"].ok is False
    assert "не найден" in by_name["unknown__Видео.mp4"].message
    assert by_name["без_разделителя.mp4"].ok is False

    rejected = incoming / "rejected"
    assert (rejected / "badperm__Нельзя.mp4").is_file()
    assert (rejected / "unknown__Видео.mp4").is_file()
    assert (rejected / "без_разделителя.mp4").is_file()
    assert (incoming / "readme.txt").is_file(), "посторонние файлы не трогаем"
    assert (incoming / "hidden.mp4.part").is_file(), "незавершённые загрузки пропускаем"

    with ctx.session() as session:
        streams = list(session.scalars(select(Stream)).all())
        assert len(streams) == 1
        assert streams[0].title == "Лучший момент"
        assert streams[0].status == "pending_analysis"
        assert streams[0].source_path and streams[0].source_path.startswith("sources/")
        assert not (incoming / "good__Лучший_момент.mp4").exists()

    # Повторное сканирование не создаёт дублей
    assert source_service.scan_incoming(ctx) == []


def test_url_download_rejects_local_and_unsupported_schemes(ctx, tmp_path):
    async def scenario() -> None:
        for url in (
            "ftp://example.com/video.mp4",
            "http://localhost/video.mp4",
            "http://127.0.0.1:8080/video.mp4",
            "http://[::1]/video.mp4",
            "http://169.254.169.254/latest/meta-data",
            "not-a-url",
            "",
        ):
            with pytest.raises(SourceError):
                await source_service.download_video_from_url(ctx, url, tmp_path / "out.mp4")
            assert not (tmp_path / "out.mp4").exists()

    asyncio.run(scenario())


def test_url_download_accepts_video_content_type_and_rejects_web_pages(ctx, tmp_path, monkeypatch):
    """Прямая ссылка без расширения по Content-Type video/* принимается; HTML и HLS — нет."""
    from aiohttp import web

    async def allow(url: str) -> None:
        return None

    monkeypatch.setattr(source_service, "_validate_public_url", allow)

    async def video(request):
        return web.Response(body=FAKE_VIDEO_BYTES, content_type="video/mp4")

    async def page(request):
        return web.Response(text="<html>not a video</html>", content_type="text/html")

    async def hls(request):
        return web.Response(text="#EXTM3U", content_type="application/vnd.apple.mpegurl")

    async def scenario() -> None:
        app = web.Application()
        app.router.add_get("/download", video)
        app.router.add_get("/page", page)
        app.router.add_get("/playlist.m3u8", hls)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        try:
            port = site._server.sockets[0].getsockname()[1]

            downloaded, filename = await source_service.download_video_from_url(
                ctx, f"http://127.0.0.1:{port}/download", tmp_path / "one.mp4"
            )
            assert downloaded == tmp_path / "one.mp4"
            assert filename == "download.mp4"
            assert downloaded.read_bytes() == FAKE_VIDEO_BYTES

            with pytest.raises(SourceError, match="веб-страницу"):
                await source_service.download_video_from_url(
                    ctx, f"http://127.0.0.1:{port}/page", tmp_path / "two.mp4"
                )
            assert not (tmp_path / "two.mp4").exists()

            with pytest.raises(SourceError, match="потоковый плейлист"):
                await source_service.download_video_from_url(
                    ctx, f"http://127.0.0.1:{port}/playlist.m3u8", tmp_path / "three.mp4"
                )
            assert not (tmp_path / "three.mp4").exists()
        finally:
            await runner.cleanup()

    asyncio.run(scenario())
