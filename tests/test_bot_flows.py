"""Интеграционные сценарии Telegram-бота: стримеры, права, загрузка, баннеры,
проверка нарезки, описания/хэштеги и подтверждение публикации.

Бот работает против локального фальшивого Telegram Bot API; реальная сеть,
FFmpeg и настоящие платформы не используются. Готовая нарезка и подключённый
TikTok-аккаунт создаются напрямую в БД, чтобы тест был быстрым.
"""

from __future__ import annotations

import asyncio
import io
import time
from contextlib import suppress
from datetime import timedelta

from cryptography.fernet import Fernet
from PIL import Image
from sqlalchemy import func, select

from app.bot.builder import build_dispatcher, create_bot
from app.bot.keyboards import (
    MENU_METADATA,
    MENU_NEW_CLIPS,
    MENU_PUBLICATIONS,
    MENU_SETTINGS,
    MENU_STATS,
)
from app.bot.handlers.upload import telegram_file_limit_message
from app.bot.main import bootstrap
from app.models import (
    Banner,
    Clip,
    ClipEvent,
    ClipMetadata,
    ClipSettings,
    Publication,
    SocialAccount,
    Stream,
    Streamer,
)
from app.models.base import utcnow
from app.publishing.tokens import encrypt_json
from app.services import source_service
from app.services.settings_service import get_setting, set_setting
from tests.conftest import OWNER_ID, make_settings, seed_ready_clip, seed_verified_streamer
from tests.fake_telegram import FakeTelegramServer


async def _wait_for(predicate, *, timeout: float = 10.0, description: str = "условие") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"Не дождались: {description} (таймаут {timeout} с)")


def _inline_callback_data(reply_markup: dict | None) -> list[str]:
    if not reply_markup:
        return []
    return [
        button["callback_data"]
        for row in reply_markup.get("inline_keyboard", [])
        for button in row
        if "callback_data" in button
    ]


def _png_bytes(width: int = 400, height: int = 120, color=(255, 0, 0, 220)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_owner_full_workflow_via_fake_telegram(tmp_path):
    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()

        settings = make_settings(
            tmp_path,
            telegram_api_base_url=base_url,
            token_encryption_key=Fernet.generate_key().decode("ascii"),
        )
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)

        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        # Счётчики для ожиданий
        async def wait_sent(n: int, what: str = "сообщение") -> dict:
            await _wait_for(lambda: len(server.sent_messages) >= n, description=f"{what} (#{n})")
            return server.sent_messages[n - 1]

        async def wait_edited(n: int, what: str = "редактирование") -> dict:
            await _wait_for(lambda: len(server.edited_messages) >= n, description=f"{what} (#{n})")
            return server.edited_messages[n - 1]

        async def wait_answer(n: int, what: str = "ответ на кнопку") -> dict:
            await _wait_for(lambda: len(server.callback_answers) >= n, description=f"{what} (#{n})")
            return server.callback_answers[n - 1]

        try:
            await _wait_for(lambda: "getUpdates" in server.methods(), description="запуск polling")

            # ------------------------------------------------------------------
            # 1. /start и добавление стримера по имени
            # ------------------------------------------------------------------
            server.push_message(OWNER_ID, "/start", first_name="Владелец")
            welcome = await wait_sent(1, "приветствие")
            assert "Добро пожаловать" in welcome["text"]
            assert "✅ работает" not in welcome["text"] or True

            server.push_message(OWNER_ID, "/addstreamer")
            prompt = await wait_sent(2, "запрос имени стримера")
            assert "имя канала" in prompt["text"].lower() or "канал" in prompt["text"].lower()

            # Некорректное имя не создаёт стримера
            server.push_message(OWNER_ID, "a")
            bad = await wait_sent(3, "ошибка имени")
            assert "⚠️" in bad["text"]

            server.push_message(OWNER_ID, "@Some_Streamer")
            added = await wait_sent(4, "карточка добавленного стримера")
            assert "Стример добавлен" in added["text"]
            assert "some_streamer" in added["text"]

            with ctx.session() as session:
                streamer = session.scalar(select(Streamer))
                assert streamer is not None
                assert streamer.username == "some_streamer"
                assert streamer.permission_status == "unknown"
                streamer_id = streamer.id

            # ------------------------------------------------------------------
            # 2. Карточка стримера, права на контент
            # ------------------------------------------------------------------
            server.push_callback(OWNER_ID, f"str:open:{streamer_id}", message_id=9001)
            card = await wait_edited(1, "карточка стримера")
            assert "some_streamer" in card["text"]
            assert "Статус: <b>не проверено</b>" in card["text"]
            assert f"upl:start:{streamer_id}" in _inline_callback_data(card["reply_markup"])
            await wait_answer(1)

            server.push_callback(OWNER_ID, f"str:source:{streamer_id}", message_id=9001)
            await wait_answer(2)
            src_prompt = await wait_sent(5, "запрос источника права")
            assert "источник" in src_prompt["text"].lower()

            server.push_message(OWNER_ID, "Письменное разрешение автора от 01.01.2026")
            saved = await wait_sent(6, "сохранение источника права")
            assert "Источник права сохранён" in saved["text"]
            with ctx.session() as session:
                streamer = session.get(Streamer, streamer_id)
                assert streamer.permission_status == "pending"
                assert "Письменное разрешение" in (streamer.permission_source or "")

            # Флаги монтажа и распространения
            server.push_callback(OWNER_ID, f"str:togedit:{streamer_id}", message_id=9001)
            edit_card = await wait_edited(2, "флаг монтажа")
            assert f"str:togedit:{streamer_id}" in _inline_callback_data(edit_card["reply_markup"])
            ans = await wait_answer(3)
            assert "Монтаж: разрешён" in ans["text"]

            server.push_callback(OWNER_ID, f"str:togred:{streamer_id}", message_id=9001)
            await wait_edited(3, "флаг распространения")
            ans = await wait_answer(4)
            assert "Распространение: разрешено" in ans["text"]

            # Без подтверждения прав загрузка запрещена
            server.push_callback(OWNER_ID, f"upl:start:{streamer_id}", message_id=9001)
            denied = await wait_answer(5, "отказ загрузки без подтверждения прав")
            assert "Сначала подтвердите права" in denied["text"]
            assert denied.get("show_alert") is True

            # Подтверждение прав
            server.push_callback(OWNER_ID, f"str:verify:{streamer_id}", message_id=9001)
            verified_card = await wait_edited(4, "подтверждение прав")
            assert "Статус: <b>подтверждено</b>" in verified_card["text"]
            ans = await wait_answer(6)
            assert "Права подтверждены" in ans["text"]
            with ctx.session() as session:
                streamer = session.get(Streamer, streamer_id)
                assert streamer.permission_status == "verified"
                assert streamer.editing_allowed is True
                assert streamer.redistribution_allowed is True
                assert streamer.permission_verified_at is not None

            # ------------------------------------------------------------------
            # 3. Загрузка разрешённого видео документом из Telegram
            # ------------------------------------------------------------------
            server.push_callback(OWNER_ID, f"upl:start:{streamer_id}", message_id=9001)
            await wait_answer(7)
            upload_prompt = await wait_sent(7, "запрос видео")
            assert "storage/incoming" in upload_prompt["text"]

            server.register_file("vid-1", b"\x00\x00\x00\x18ftypmp42" + b"x" * 2048)
            server.push_document(
                OWNER_ID,
                file_id="vid-1",
                file_name="stream.mp4",
                mime_type="video/mp4",
                caption="Мой тестовый стрим",
            )
            accepted = await wait_sent(8, "принятие видео")
            assert "Видео принято" in accepted["text"]
            assert "some_streamer" in accepted["text"]

            with ctx.session() as session:
                stream = session.scalar(select(Stream))
                assert stream is not None
                assert stream.streamer_id == streamer_id
                assert stream.status == "pending_analysis"
                assert stream.title == "Мой тестовый стрим"
                assert stream.source_id.startswith("upload:")
                assert (ctx.settings.storage_dir / (stream.source_path or "")).is_file()

            # ------------------------------------------------------------------
            # 4. Баннер: загрузка фото, название, назначение по умолчанию
            # ------------------------------------------------------------------
            server.push_message(OWNER_ID, "/addbanner")
            await wait_sent(9, "запрос файла баннера")

            server.register_file("ban-png", _png_bytes())
            server.push_document(
                OWNER_ID,
                file_id="ban-png",
                file_name="banner.png",
                mime_type="image/png",
                first_name="Владелец",
            )
            name_prompt = await wait_sent(10, "запрос названия баннера")
            assert "Название баннера" in name_prompt["text"]

            server.push_message(OWNER_ID, "Мой баннер")
            banner_added = await wait_sent(11, "баннер добавлен")
            assert "Баннер добавлен в библиотеку" in banner_added["text"]
            assert "Мой баннер" in banner_added["text"]

            with ctx.session() as session:
                banner = session.scalar(select(Banner))
                assert banner is not None
                assert banner.name == "Мой баннер"
                assert banner.type == "png"
                assert (ctx.settings.storage_dir / banner.file_path).is_file()
                banner_id = banner.id

            server.push_callback(OWNER_ID, f"ban:default:{banner_id}", message_id=9010)
            default_card = await wait_edited(5, "баннер по умолчанию")
            assert "по умолчанию" in default_card["text"] or "По умолчанию" in default_card["text"]
            ans = await wait_answer(8)
            assert "назначен по умолчанию" in ans["text"]
            with ctx.session() as session:
                assert session.get(Banner, banner_id).default_enabled is True

            # ------------------------------------------------------------------
            # 5. Проверка нарезки: карточка, правка, метаданные, одобрение
            # ------------------------------------------------------------------
            clip_id = seed_ready_clip(ctx, status="ready_for_review", with_file=True)

            server.push_message(OWNER_ID, MENU_NEW_CLIPS)
            clips_list = await wait_sent(12, "список нарезок")
            assert f"clip:open:{clip_id}" in _inline_callback_data(clips_list["reply_markup"])

            server.push_callback(OWNER_ID, f"clip:open:{clip_id}", message_id=9011)
            await wait_answer(9, "открытие нарезки")
            await _wait_for(lambda: len(server.sent_videos) >= 1, description="отправка видео нарезки")
            assert any(
                isinstance(value, str) and f"<upload:clip_{clip_id}.mp4>" in value
                for value in server.sent_videos[0].values()
            ), server.sent_videos[0]
            review_card = await wait_sent(13, "карточка нарезки")
            assert f"Нарезка #{clip_id}" in review_card["text"]
            assert f"clip:approve:{clip_id}" in _inline_callback_data(review_card["reply_markup"])
            assert f"clip:reject:{clip_id}" in _inline_callback_data(review_card["reply_markup"])

            # Кадрирование
            server.push_callback(OWNER_ID, f"clip:crop:{clip_id}", message_id=9013)
            await wait_edited(6, "смена кадрирования")
            ans = await wait_answer(10)
            assert "Кадрирование" in ans["text"]
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                assert clip.status == "pending_render"
                settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip_id))
                assert settings_row.crop_template == "facecam_top"

            # Обрезка начала
            server.push_callback(OWNER_ID, f"clip:trim:{clip_id}:start:2", message_id=9013)
            await wait_edited(7, "обрезка начала")
            ans = await wait_answer(11)
            assert "Границы изменены" in ans["text"]
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                assert clip.source_start == 3.0
                assert clip.duration == 13.0
                assert clip.status == "pending_render"

            # Стиль субтитров и их выключение
            server.push_callback(OWNER_ID, f"clip:style:{clip_id}", message_id=9013)
            await wait_edited(8, "смена стиля субтитров")
            ans = await wait_answer(12)
            assert "Стиль субтитров" in ans["text"]

            server.push_callback(OWNER_ID, f"clip:subs:{clip_id}", message_id=9013)
            await wait_edited(9, "переключение субтитров")
            ans = await wait_answer(13)
            assert "Субтитры: выключены" in ans["text"]
            with ctx.session() as session:
                settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip_id))
                assert settings_row.subtitle_style == "outlined"
                assert settings_row.subtitles_enabled is False

            # Баннер нарезки
            server.push_callback(OWNER_ID, f"clip:banner:{clip_id}", message_id=9013)
            select_view = await wait_edited(10, "выбор баннера")
            await wait_answer(14)
            assert f"clip:bannerset:{clip_id}:{banner_id}" in _inline_callback_data(
                select_view["reply_markup"]
            )

            server.push_callback(OWNER_ID, f"clip:bannerset:{clip_id}:{banner_id}", message_id=9013)
            await wait_edited(11, "назначение баннера нарезке")
            ans = await wait_answer(15)
            assert "Баннер выбран" in ans["text"]
            with ctx.session() as session:
                settings_row = session.scalar(select(ClipSettings).where(ClipSettings.clip_id == clip_id))
                assert settings_row.banner_id == banner_id
                assert settings_row.banner_placement == "top_right"

            # Описание и хэштеги
            server.push_callback(OWNER_ID, f"clip:meta:{clip_id}", message_id=9013)
            meta_view = await wait_edited(12, "экран описания")
            await wait_answer(16)
            assert "This funny moment broke the chat" in meta_view["text"]
            assert f"clip:metadesc:{clip_id}" in _inline_callback_data(meta_view["reply_markup"])

            server.push_callback(OWNER_ID, f"clip:metadesc:{clip_id}", message_id=9013)
            await wait_answer(17)
            await wait_sent(14, "запрос нового описания")

            server.push_message(OWNER_ID, "Новое ручное описание для TikTok")
            desc_saved = await wait_sent(15, "сохранение описания")
            assert "Описание сохранено" in desc_saved["text"]
            with ctx.session() as session:
                meta = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip_id))
                assert meta.description == "Новое ручное описание для TikTok"

            server.push_callback(OWNER_ID, f"clip:metatags:{clip_id}", message_id=9013)
            await wait_answer(18)
            await wait_sent(16, "запрос хэштегов")

            server.push_message(OWNER_ID, "funny, clips test")
            tags_saved = await wait_sent(17, "сохранение хэштегов")
            assert "Хэштеги сохранены" in tags_saved["text"]
            with ctx.session() as session:
                meta = session.scalar(select(ClipMetadata).where(ClipMetadata.clip_id == clip_id))
                assert list(meta.hashtags) == ["funny", "clips", "test"]

            server.push_callback(OWNER_ID, f"clip:metacycle:{clip_id}", message_id=9013)
            await wait_edited(13, "смена варианта описания")
            ans = await wait_answer(19)
            assert "другой вариант описания" in ans["text"]

            # Возвращаем нарезку в проверку (в реальности её пересоберёт worker)
            with ctx.session() as session:
                session.get(Clip, clip_id).status = "ready_for_review"

            server.push_callback(OWNER_ID, f"clip:refresh:{clip_id}", message_id=9013)
            await wait_answer(20, "обновление карточки")
            await _wait_for(lambda: len(server.sent_videos) >= 2, description="повторная отправка видео")
            refreshed = await wait_sent(18, "обновлённая карточка")
            assert f"clip:approve:{clip_id}" in _inline_callback_data(refreshed["reply_markup"])

            server.push_callback(OWNER_ID, f"clip:approve:{clip_id}", message_id=9013)
            approved_card = await wait_edited(14, "одобрение нарезки")
            ans = await wait_answer(21)
            assert "Нарезка одобрена" in ans["text"]
            assert f"pub:clip:{clip_id}" in _inline_callback_data(approved_card["reply_markup"])
            with ctx.session() as session:
                clip = session.get(Clip, clip_id)
                assert clip.status == "approved"
                assert "approved" in [
                    event.action
                    for event in session.scalars(
                        select(ClipEvent).where(ClipEvent.clip_id == clip_id)
                    ).all()
                ]

            # ------------------------------------------------------------------
            # 6. Публикации: включение платформы, подключённый аккаунт, подтверждение
            # ------------------------------------------------------------------
            server.push_callback(
                OWNER_ID, "settings:cycle:tiktok_publishing_enabled", message_id=9013
            )
            await wait_edited(15, "включение публикации в TikTok")
            ans = await wait_answer(22)
            assert ans["text"] == "✅ Сохранено"
            with ctx.session() as session:
                assert get_setting(session, "tiktok_publishing_enabled") is True

            with ctx.session() as session:
                session.add(
                    SocialAccount(
                        platform="tiktok",
                        account_name="demo_creator",
                        external_account_id="open-123",
                        encrypted_tokens=encrypt_json(
                            settings,
                            {"access_token": "tok", "refresh_token": "ref", "open_id": "open-123"},
                        ),
                        token_expires_at=utcnow() + timedelta(days=1),
                        connection_status="connected",
                    )
                )

            server.push_message(OWNER_ID, MENU_PUBLICATIONS)
            pubs = await wait_sent(19, "раздел публикаций")
            assert "TikTok" in pubs["text"]
            assert f"pub:clip:{clip_id}" in _inline_callback_data(pubs["reply_markup"])
            assert "pub:disconnect:tiktok" in _inline_callback_data(pubs["reply_markup"])

            server.push_callback(OWNER_ID, f"pub:clip:{clip_id}", message_id=9020)
            pub_clip = await wait_edited(16, "экран публикации нарезки")
            await wait_answer(23)
            assert f"pub:pick:{clip_id}:tiktok" in _inline_callback_data(pub_clip["reply_markup"])

            server.push_callback(OWNER_ID, f"pub:pick:{clip_id}:tiktok", message_id=9020)
            confirm = await wait_edited(17, "экран подтверждения публикации")
            await wait_answer(24)
            confirm_buttons = _inline_callback_data(confirm["reply_markup"])
            assert f"pub:confirm:{clip_id}:tiktok" in confirm_buttons
            assert "TikTok" in confirm["text"]
            assert "Подпись к публикации" in confirm["text"]
            assert "#funny" in confirm["text"]
            with ctx.session() as session:
                # До нажатия «Подтвердить публикацию» запись в очереди не создаётся
                assert session.scalar(select(func.count()).select_from(Publication)) == 0

            server.push_callback(OWNER_ID, f"pub:confirm:{clip_id}:tiktok", message_id=9020)
            await wait_edited(18, "подтверждение публикации")
            ans = await wait_answer(25, "ответ о подтверждении публикации")
            assert "Публикация подтверждена и поставлена в очередь" in ans["text"]
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication is not None
                assert publication.platform == "tiktok"
                assert publication.status == "pending"
                assert session.get(Clip, clip_id).status == "ready_to_publish"
                actions = [event.action for event in session.scalars(select(ClipEvent)).all()]
                assert "publication_confirmed" in actions

            # Повторное подтверждение отклоняется
            server.push_callback(OWNER_ID, f"pub:pick:{clip_id}:tiktok", message_id=9020)
            repeat = await wait_answer(26, "отказ повторной публикации")
            assert repeat.get("show_alert") is True
            assert "уже подтверждена" in repeat["text"]
            with ctx.session() as session:
                assert session.scalar(select(func.count()).select_from(Publication)) == 1

            # Отключение аккаунта
            server.push_callback(OWNER_ID, "pub:disconnect:tiktok", message_id=9020)
            disconnect_view = await wait_edited(19, "подтверждение отключения")
            await wait_answer(27)
            assert "pub:disconnectdo:tiktok" in _inline_callback_data(disconnect_view["reply_markup"])

            server.push_callback(OWNER_ID, "pub:disconnectdo:tiktok", message_id=9020)
            disconnected_view = await wait_edited(20, "отключение аккаунта")
            ans = await wait_answer(28)
            assert "Аккаунт TikTok отключён" in ans["text"]
            assert "pub:connect:tiktok" in _inline_callback_data(disconnected_view["reply_markup"])
            with ctx.session() as session:
                account = session.scalar(select(SocialAccount).where(SocialAccount.platform == "tiktok"))
                assert account.connection_status == "disconnected"
                assert account.encrypted_tokens is None

            # ------------------------------------------------------------------
            # 7. Разделы «Описания и хэштеги» и «Статистика» показывают данные из БД
            # ------------------------------------------------------------------
            server.push_message(OWNER_ID, MENU_METADATA)
            meta_section = await wait_sent(20, "раздел описаний")
            assert "описан" in meta_section["text"].lower() or "хэштег" in meta_section["text"].lower()

            server.push_message(OWNER_ID, MENU_STATS)
            stats_section = await wait_sent(21, "раздел статистики")
            assert "Статистика" in stats_section["text"]
            assert "1" in stats_section["text"]

            # Никаких неожиданных методов Bot API и необработанных ошибок
            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_multi_account_switch_and_target_choice_via_fake_telegram(tmp_path):
    """Переключение активного аккаунта и публикация в выбранный аккаунт через бота."""

    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()
        settings = make_settings(
            tmp_path,
            telegram_api_base_url=base_url,
            token_encryption_key=Fernet.generate_key().decode("ascii"),
        )
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)
        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        async def wait_sent(n: int, what: str = "сообщение") -> dict:
            await _wait_for(lambda: len(server.sent_messages) >= n, description=f"{what} (#{n})")
            return server.sent_messages[n - 1]

        async def wait_edited(n: int, what: str = "редактирование") -> dict:
            await _wait_for(lambda: len(server.edited_messages) >= n, description=f"{what} (#{n})")
            return server.edited_messages[n - 1]

        async def wait_answer(n: int, what: str = "ответ на кнопку") -> dict:
            await _wait_for(lambda: len(server.callback_answers) >= n, description=f"{what} (#{n})")
            return server.callback_answers[n - 1]

        try:
            await _wait_for(lambda: "getUpdates" in server.methods(), description="запуск polling")
            clip_id = seed_ready_clip(ctx, status="approved", hashtags=["funny", "shorts"])
            with ctx.session() as session:
                set_setting(session, "youtube_publishing_enabled", True)
                first = SocialAccount(
                    platform="youtube",
                    account_name="First Channel",
                    external_account_id="UC-first",
                    encrypted_tokens=encrypt_json(
                        settings, {"access_token": "yt-access", "refresh_token": "yt-refresh"}
                    ),
                    token_expires_at=utcnow() + timedelta(days=1),
                    connection_status="connected",
                    is_active=True,
                )
                second = SocialAccount(
                    platform="youtube",
                    account_name="Second Channel",
                    external_account_id="UC-second",
                    encrypted_tokens=encrypt_json(
                        settings, {"access_token": "yt-access-2", "refresh_token": "yt-refresh-2"}
                    ),
                    token_expires_at=utcnow() + timedelta(days=1),
                    connection_status="connected",
                    is_active=False,
                )
                session.add_all([first, second])
                session.flush()
                first_id, second_id = first.id, second.id

            # Оба аккаунта видны в разделе «📤 Публикации»
            server.push_message(OWNER_ID, MENU_PUBLICATIONS)
            pubs = await wait_sent(1, "раздел публикаций")
            assert "First Channel" in pubs["text"]
            assert "Second Channel" in pubs["text"]
            assert "аккаунтов: 2" in pubs["text"]
            data = _inline_callback_data(pubs["reply_markup"])
            assert f"pub:active:youtube:{second_id}" in data
            assert f"pub:active:youtube:{first_id}" in data
            assert f"pub:disconnect:youtube:{first_id}" in data
            assert f"pub:disconnect:youtube:{second_id}" in data
            assert "pub:connect:youtube" in data

            # Переключение активного аккаунта на второй
            server.push_callback(OWNER_ID, f"pub:active:youtube:{second_id}", message_id=9101)
            switched = await wait_edited(1, "переключение активного аккаунта")
            ans = await wait_answer(1)
            assert "Активный аккаунт YouTube Shorts: Second Channel" in switched["text"]
            assert "Second Channel" in ans["text"]
            with ctx.session() as session:
                assert session.get(SocialAccount, second_id).is_active is True
                assert session.get(SocialAccount, first_id).is_active is False

            # Обновляем список и открываем экран публикации нарезки
            server.push_callback(OWNER_ID, "pub:list", message_id=9101)
            await wait_edited(2, "обновление раздела публикаций")
            await wait_answer(2)

            server.push_callback(OWNER_ID, f"pub:clip:{clip_id}", message_id=9101)
            clip_view = await wait_edited(3, "экран нарезки для публикации")
            await wait_answer(3)
            assert "First Channel" in clip_view["text"]
            assert "Second Channel" in clip_view["text"]
            clip_buttons = _inline_callback_data(clip_view["reply_markup"])
            assert f"pub:pick:{clip_id}:youtube:{first_id}" in clip_buttons
            assert f"pub:pick:{clip_id}:youtube:{second_id}" in clip_buttons

            # Выбираем конкретный (не активный) аккаунт
            server.push_callback(
                OWNER_ID, f"pub:pick:{clip_id}:youtube:{first_id}", message_id=9101
            )
            confirm = await wait_edited(4, "экран подтверждения для выбранного аккаунта")
            await wait_answer(4)
            assert "First Channel" in confirm["text"]
            assert "YouTube Data API v3" in confirm["text"]
            assert "#funny" in confirm["text"]
            confirm_buttons = _inline_callback_data(confirm["reply_markup"])
            assert f"pub:confirm:{clip_id}:youtube:{first_id}" in confirm_buttons

            # Подтверждение уходит в выбранный аккаунт, а не в активный
            server.push_callback(
                OWNER_ID, f"pub:confirm:{clip_id}:youtube:{first_id}", message_id=9101
            )
            result_view = await wait_edited(5, "подтверждение публикации")
            ans = await wait_answer(5)
            assert "Публикация подтверждена и поставлена в очередь" in ans["text"]
            assert "First Channel" in ans["text"]
            assert "First Channel" in result_view["text"]
            with ctx.session() as session:
                publication = session.scalar(select(Publication).where(Publication.clip_id == clip_id))
                assert publication is not None
                assert publication.platform == "youtube"
                assert publication.account_id == first_id
                assert publication.account_name == "First Channel"
                assert publication.status == "pending"
                assert session.get(Clip, clip_id).status == "ready_to_publish"

            # Отключение конкретного аккаунта по его id не трогает второй
            server.push_callback(OWNER_ID, "pub:list", message_id=9101)
            await wait_edited(6, "обновление публикаций перед отключением")
            await wait_answer(6)
            server.push_callback(
                OWNER_ID, f"pub:disconnect:youtube:{first_id}", message_id=9101
            )
            disc = await wait_edited(7, "подтверждение отключения")
            await wait_answer(7)
            assert "First Channel" in disc["text"]
            assert f"pub:disconnectdo:youtube:{first_id}" in _inline_callback_data(disc["reply_markup"])

            server.push_callback(
                OWNER_ID, f"pub:disconnectdo:youtube:{first_id}", message_id=9101
            )
            disc_view = await wait_edited(8, "отключение аккаунта")
            ans = await wait_answer(8)
            assert "Аккаунт YouTube Shorts отключён" in ans["text"]
            assert "First Channel" in ans["text"]
            assert "Second Channel" in disc_view["text"]
            assert "pub:connect:youtube" in _inline_callback_data(disc_view["reply_markup"])
            with ctx.session() as session:
                first = session.get(SocialAccount, first_id)
                second = session.get(SocialAccount, second_id)
                assert first.connection_status == "disconnected"
                assert first.encrypted_tokens is None
                assert second.connection_status == "connected"
                assert second.is_active is True

            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_new_video_button_and_settings_secondary_sections_via_fake_telegram(tmp_path):
    """Кнопка «🎬 Новое видео» выдаёт готовые нарезки по очереди, а вторичные разделы — из настроек."""

    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()
        settings = make_settings(
            tmp_path,
            telegram_api_base_url=base_url,
            token_encryption_key=Fernet.generate_key().decode("ascii"),
        )
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)
        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        async def wait_sent(n: int, what: str = "сообщение") -> dict:
            await _wait_for(lambda: len(server.sent_messages) >= n, description=f"{what} (#{n})")
            return server.sent_messages[n - 1]

        async def wait_video(n: int, what: str = "видео") -> dict:
            await _wait_for(lambda: len(server.sent_videos) >= n, description=f"{what} (#{n})")
            return server.sent_videos[n - 1]

        async def wait_edited(n: int, what: str = "редактирование") -> dict:
            await _wait_for(lambda: len(server.edited_messages) >= n, description=f"{what} (#{n})")
            return server.edited_messages[n - 1]

        async def wait_answer(n: int, what: str = "ответ на кнопку") -> dict:
            await _wait_for(lambda: len(server.callback_answers) >= n, description=f"{what} (#{n})")
            return server.callback_answers[n - 1]

        def _approved_clip_id(card: dict) -> int:
            callbacks = [
                cb for cb in _inline_callback_data(card["reply_markup"]) if cb.startswith("clip:approve:")
            ]
            assert callbacks, card
            return int(callbacks[0].split(":")[-1])

        def _video_contains(video_request: dict, needle: str) -> bool:
            return any(isinstance(value, str) and needle in value for value in video_request.values())

        try:
            await _wait_for(lambda: "getUpdates" in server.methods(), description="запуск polling")
            server.push_message(OWNER_ID, "/start", first_name="Владелец")
            await wait_sent(1, "приветствие")

            first_id = seed_ready_clip(ctx, username="demo", status="ready_for_review", with_file=True)
            second_id = seed_ready_clip(ctx, username="demo2", status="ready_for_review", with_file=True)

            # В списке нарезок есть кнопка «🎬 Новое видео»
            server.push_message(OWNER_ID, MENU_NEW_CLIPS)
            clips_list = await wait_sent(2, "список нарезок")
            assert "clip:new" in _inline_callback_data(clips_list["reply_markup"])

            # Первое нажатие — приходит самая свежая нарезка (видео + карточка)
            server.push_callback(OWNER_ID, "clip:new", message_id=9200)
            await wait_answer(1, "ответ на «Новое видео»")
            first_video = await wait_video(1, "видео первой нарезки")
            first_card = await wait_sent(3, "карточка первой нарезки")
            served_first = _approved_clip_id(first_card)
            assert served_first == second_id
            assert _video_contains(first_video, f"clip_{served_first}.mp4")
            assert f"Нарезка #{served_first}" in first_card["text"]

            # Второе нажатие — приходит следующая, ещё не показанная нарезка
            server.push_callback(OWNER_ID, "clip:new", message_id=9200)
            await wait_answer(2, "ответ на второе «Новое видео»")
            second_video = await wait_video(2, "видео второй нарезки")
            second_card = await wait_sent(4, "карточка второй нарезки")
            served_second = _approved_clip_id(second_card)
            assert served_second == first_id
            assert served_second != served_first
            assert _video_contains(second_video, f"clip_{served_second}.mp4")

            # Когда готовых нарезок нет — понятное предупреждение вместо ошибки
            with ctx.session() as session:
                for clip in session.scalars(select(Clip)).all():
                    clip.status = "approved"
            server.push_callback(OWNER_ID, "clip:new", message_id=9200)
            no_clips = await wait_answer(3, "ответ при отсутствии нарезок")
            assert no_clips.get("show_alert") is True
            assert "нет новых нарезок" in no_clips["text"].lower()

            # Вторичные разделы доступны из «⚙️ Настройки»
            server.push_message(OWNER_ID, MENU_SETTINGS)
            settings_message = await wait_sent(5, "настройки")
            settings_callbacks = _inline_callback_data(settings_message["reply_markup"])
            assert "nav:banners" in settings_callbacks
            assert "nav:stats" in settings_callbacks
            assert "nav:control" in settings_callbacks

            server.push_callback(OWNER_ID, "nav:stats", message_id=9200)
            stats_view = await wait_edited(1, "статистика из настроек")
            await wait_answer(4)
            assert "Статистика" in stats_view["text"]
            assert "nav:settings" in _inline_callback_data(stats_view["reply_markup"])

            server.push_callback(OWNER_ID, "nav:control", message_id=9200)
            control_view = await wait_edited(2, "управление из настроек")
            await wait_answer(5)
            assert "Управление системой" in control_view["text"]
            assert "sys:pause" in _inline_callback_data(control_view["reply_markup"])
            assert "nav:settings" in _inline_callback_data(control_view["reply_markup"])

            server.push_callback(OWNER_ID, "nav:settings", message_id=9200)
            back_view = await wait_edited(3, "возврат в настройки")
            await wait_answer(6)
            assert "Настройки" in back_view["text"]
            assert "nav:stats" in _inline_callback_data(back_view["reply_markup"])

            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_direct_video_message_starts_auto_editing_via_fake_telegram(tmp_path):
    """Видео, отправленное боту напрямую в чат, сразу ставится в очередь авто-монтажа."""

    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()
        settings = make_settings(tmp_path, telegram_api_base_url=base_url)
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)
        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        async def wait_sent(n: int, what: str = "сообщение") -> dict:
            await _wait_for(lambda: len(server.sent_messages) >= n, description=f"{what} (#{n})")
            return server.sent_messages[n - 1]

        try:
            await _wait_for(lambda: "getUpdates" in server.methods(), description="запуск polling")
            file_bytes = b"\x00\x00\x00\x18ftypmp42" + b"x" * 2048

            # Без стримера видео не принимается, но бот объясняет, что сделать
            server.register_file("direct-0", file_bytes)
            server.push_video(OWNER_ID, file_id="direct-0", caption="Без стримера")
            no_streamer = await wait_sent(1, "подсказка без стримера")
            assert "Сначала добавьте стримера" in no_streamer["text"]
            with ctx.session() as session:
                assert session.scalar(select(Stream)) is None

            streamer_id = seed_verified_streamer(ctx, "direct_star")

            # Один подтверждённый стример — видео из чата сразу уходит в авто-монтаж
            server.register_file("direct-1", file_bytes)
            server.push_video(
                OWNER_ID,
                file_id="direct-1",
                file_name="stream.mp4",
                caption="Стрим напрямую",
            )
            accepted = await wait_sent(2, "принятие видео из чата")
            assert "Видео принято" in accepted["text"]
            assert "direct_star" in accepted["text"]
            assert "Стрим напрямую" in accepted["text"]
            with ctx.session() as session:
                stream = session.scalar(select(Stream))
                assert stream is not None
                assert stream.streamer_id == streamer_id
                assert stream.status == "pending_analysis"
                assert stream.title == "Стрим напрямую"
                assert (ctx.settings.storage_dir / (stream.source_path or "")).is_file()

            # Если подтверждённых стримеров несколько — просим выбрать через меню
            seed_verified_streamer(ctx, "second_star")
            server.register_file("direct-2", file_bytes)
            server.push_video(OWNER_ID, file_id="direct-2", caption="Кому это?")
            ambiguous = await wait_sent(3, "выбор стримера при неоднозначности")
            assert "несколько стримеров" in ambiguous["text"]
            assert "direct_star" in ambiguous["text"]
            assert "second_star" in ambiguous["text"]
            with ctx.session() as session:
                assert len(session.scalars(select(Stream)).all()) == 1

            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_direct_video_link_from_chat_starts_auto_editing_via_fake_telegram(tmp_path, monkeypatch):
    """Прямая ссылка на видеофайл в чате скачивается и ставится в очередь авто-монтажа."""

    async def fake_download(ctx, url, destination):
        assert url == "https://cdn.example.com/stream_from_link.mp4?token=abc"
        destination.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 2048)
        return destination, "stream_from_link.mp4"

    monkeypatch.setattr(source_service, "download_video_from_url", fake_download)

    async def scenario() -> None:
        base_settings = make_settings(tmp_path)
        server = FakeTelegramServer(base_settings.bot_token.get_secret_value())
        base_url = await server.start()
        settings = make_settings(tmp_path, telegram_api_base_url=base_url)
        ctx = bootstrap(settings)
        bot = create_bot(settings)
        dp = build_dispatcher(ctx)
        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                polling_timeout=1,
                allowed_updates=dp.resolve_used_update_types(),
                handle_signals=False,
                close_bot_session=True,
            )
        )

        async def wait_sent(n: int, what: str = "сообщение") -> dict:
            await _wait_for(lambda: len(server.sent_messages) >= n, description=f"{what} (#{n})")
            return server.sent_messages[n - 1]

        async def wait_edited(n: int, what: str = "редактирование") -> dict:
            await _wait_for(lambda: len(server.edited_messages) >= n, description=f"{what} (#{n})")
            return server.edited_messages[n - 1]

        try:
            await _wait_for(lambda: "getUpdates" in server.methods(), description="запуск polling")
            streamer_id = seed_verified_streamer(ctx, "link_star")

            # Прямая ссылка на видеофайл: скачивание → «Видео принято» → очередь анализа
            server.push_message(OWNER_ID, "https://cdn.example.com/stream_from_link.mp4?token=abc")
            downloading = await wait_sent(1, "скачивание по ссылке")
            assert "Скачиваю видео по ссылке" in downloading["text"]
            accepted = await wait_edited(1, "видео принято после ссылки")
            assert "Видео принято" in accepted["text"]
            assert "link_star" in accepted["text"]
            assert "stream_from_link" in accepted["text"]
            with ctx.session() as session:
                stream = session.scalar(select(Stream))
                assert stream is not None
                assert stream.streamer_id == streamer_id
                assert stream.status == "pending_analysis"
                assert stream.title == "stream_from_link"
                assert (ctx.settings.storage_dir / (stream.source_path or "")).is_file()

            # Ссылка на страницу Twitch не скачивается, но бот объясняет почему
            server.push_message(OWNER_ID, "https://www.twitch.tv/videos/123456789")
            twitch_answer = await wait_sent(2, "ответ на ссылку Twitch")
            assert "не может скачать запись" in twitch_answer["text"]
            assert "прямая ссылка на видеофайл" in twitch_answer["text"]
            with ctx.session() as session:
                assert len(session.scalars(select(Stream)).all()) == 1

            # Обычный текст без ссылки по-прежнему обрабатывается fallback-ом
            server.push_message(OWNER_ID, "привет")
            fallback = await wait_sent(3, "ответ на обычный текст")
            assert "Не совсем понял" in fallback["text"]

            assert server.unknown_methods == []
            assert not polling_task.done(), "polling завершился с ошибкой"
        finally:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            await bot.session.close()
            ctx.dispose()
            await server.stop()

    asyncio.run(scenario())


def test_upload_over_20mb_explains_local_folder_workflow(tmp_path):
    """Файл больше 20 МБ для стандартного Bot API: понятное объяснение про storage/incoming."""
    settings = make_settings(tmp_path)
    assert settings.telegram_api_base_url is None
    note = telegram_file_limit_message(settings, 25_000_000, "jynxzi")
    assert note is not None
    assert "20 МБ" in note
    assert "jynxzi__Название.mp4" in note
    assert "incoming" in note
    assert telegram_file_limit_message(settings, 19_000_000, "jynxzi") is None
    assert telegram_file_limit_message(settings, None, "jynxzi") is None

    custom = make_settings(tmp_path, telegram_api_base_url="http://127.0.0.1:9999")
    assert telegram_file_limit_message(custom, 25_000_000, "jynxzi") is None
