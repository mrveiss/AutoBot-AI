# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23107: a channel voice note reaches the agent as its words, or as an honest "could not be read".

The channel services, the chosen engine and the length probe are faked; the gateway adapters, the routes'
reply paths, the choice (``voice_processing.by_choice``) and the type check are real.
"""

import asyncio
import contextlib
import io
import logging
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.field_encryption import FieldDecryptionError
from autobot_shared.http_egress_guard import EGRESS_POLICY
from services import channel_turn_order as order
from services import channel_voice_note as voice_note
from services.channel_media import MediaTooLarge, read_body
from services.gateway.gateway_manager import GatewayManager

pytestmark = pytest.mark.asyncio

OGG = b"OggS" + b"\x00" * 60
SAID = "um, turn the, the lights off"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """No Redis for ingest governance or for the queue checks; a fresh transcription bound per test."""
    allowed = AsyncMock(return_value=SimpleNamespace(allowed=True))
    monkeypatch.setattr("services.gateway.gateway_manager.ingest_governor.evaluate", allowed)
    monkeypatch.setattr("services.telegram_bot_service.TelegramBotService.from_redis", AsyncMock())
    monkeypatch.setattr("services.whatsapp_service.build_integration", AsyncMock())
    monkeypatch.setattr(voice_note, "_slots", None)


@pytest.fixture
def speech(monkeypatch):
    """This server is the chosen engine; it hears SAID in a 4 second note."""
    state = SimpleNamespace(
        whisper=AsyncMock(return_value={"text": SAID, "language": "en"}), length=AsyncMock(return_value=4.0)
    )
    state.recognise = state.whisper
    monkeypatch.setattr("voice_processing.providers.selection.recognition_choice", lambda: "local")
    monkeypatch.setattr("api.voice._transcribe_with_whisper", state.whisper)
    monkeypatch.setattr(voice_note, "_decoded_seconds", state.length)
    return state


def _choose(monkeypatch, choice) -> None:
    monkeypatch.setattr("voice_processing.providers.selection.recognition_choice", lambda: choice)


async def _read(audio=OGG, caption=""):
    from api.channel_recognition import recognise_here

    return await voice_note.read_voice_note(AsyncMock(return_value=audio), recognise_here, caption)


async def test_the_words_become_the_content_marked_as_a_voice_note(speech) -> None:
    turn = await _read(caption="for the office")
    assert turn.content == f"for the office\n\n{voice_note.TRANSCRIPT_MARK}\n{SAID}"
    assert turn.notice == ""
    speech.whisper.assert_awaited_once_with(OGG, "audio/ogg")  # no language named: the speaker's (#20113)


async def test_a_chosen_provider_hears_it_and_this_server_does_not(speech, monkeypatch) -> None:
    _choose(monkeypatch, "deepgram")
    provider = AsyncMock(return_value={"text": SAID, "language": "lv"})
    monkeypatch.setattr("voice_processing.by_choice.clip_result", provider)

    assert (await _read()).content.endswith(SAID)
    provider.assert_awaited_once_with(OGG, "")
    speech.whisper.assert_not_awaited()


def _unread(turn, code: str) -> None:
    reason = voice_note.REASONS[code]
    assert turn.notice == f"I could not read your voice note: {reason}."
    assert turn.content == f"[Voice note that could not be read: {reason}. The sender has been told.]"


async def test_with_nothing_configured_nothing_is_downloaded(speech, monkeypatch) -> None:
    _choose(monkeypatch, None)
    fetch = AsyncMock(return_value=OGG)

    _unread(await voice_note.read_voice_note(fetch, speech.recognise), "not_configured")
    fetch.assert_not_awaited()
    speech.whisper.assert_not_awaited()


async def test_a_failing_provider_is_not_replaced_by_this_server(speech, monkeypatch) -> None:
    from voice_processing.by_choice import RecognitionRefused

    _choose(monkeypatch, "deepgram")
    refused = RecognitionRefused(status_code=502, detail="vendor words")
    monkeypatch.setattr("voice_processing.by_choice.clip_result", AsyncMock(side_effect=refused))

    turn = await _read()
    _unread(turn, "engine")
    assert "vendor words" not in turn.content + turn.notice
    speech.whisper.assert_not_awaited()


async def test_a_failing_engine_gives_no_exception_text_and_logs_no_content(speech, caplog) -> None:
    speech.whisper.side_effect = RuntimeError("secret words of the engine")

    with caplog.at_level(logging.DEBUG):
        turn = await _read(caption="private caption")

    assert "secret words" not in turn.content + turn.notice + caplog.text
    assert "private caption" not in caplog.text and "RuntimeError" in caplog.text


async def test_a_note_without_words_is_said_to_have_none(speech) -> None:
    speech.whisper.return_value = {"text": "", "language": "en"}
    _unread(await _read(), "silence")


@pytest.mark.parametrize(
    ("fetch", "code"),
    [
        (AsyncMock(side_effect=MediaTooLarge()), "too_large"),
        (AsyncMock(side_effect=RuntimeError("https://host/bot-token")), "download"),
        (AsyncMock(return_value=None), "download"),
        (AsyncMock(return_value=b"%PDF-1.7 not audio at all"), "format"),
    ],
)
async def test_what_cannot_be_read_is_not_recognised(speech, fetch, code) -> None:
    _unread(await voice_note.read_voice_note(fetch, speech.recognise), code)
    speech.whisper.assert_not_awaited()


async def test_the_length_limit(speech) -> None:
    speech.length.return_value = 601.0
    _unread(await _read(), "too_long")
    speech.whisper.assert_not_awaited()


async def test_the_length_limit_is_the_setting(speech, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_CHANNEL_VOICE_NOTE_MAX_SECONDS", "3")
    _unread(await _read(), "too_long")


def _wav(seconds: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x00" * 16000 * seconds)
    return buffer.getvalue()


async def test_the_length_is_that_of_the_decoded_samples() -> None:
    assert await voice_note._decoded_seconds(_wav(2)) == 2.0


@pytest.mark.parametrize(("installed", "code"), [(True, "format"), (False, "server")])
async def test_a_missing_decoder_is_not_blamed_on_the_file(monkeypatch, installed, code) -> None:
    from media.audio.decode import UndecodableAudioError

    monkeypatch.setattr("media.audio.decode.decoded_audio", MagicMock(side_effect=UndecodableAudioError("x")))
    monkeypatch.setattr(voice_note, "_has_decoder", lambda: installed)
    with pytest.raises(voice_note._Unread) as unread:
        await voice_note._decoded_seconds(OGG)
    assert unread.value.code == code


async def test_a_full_disk_is_not_blamed_on_the_file(monkeypatch) -> None:
    from media.audio.disk_reserve import DiskReserveError

    monkeypatch.setattr("media.audio.decode.decoded_audio", MagicMock(side_effect=DiskReserveError("full")))
    with pytest.raises(voice_note._Unread) as unread:
        await voice_note._decoded_seconds(OGG)
    assert unread.value.code == "server"


async def test_notes_past_the_bound_wait(speech, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX", "1")
    gate, entered, started = asyncio.Event(), asyncio.Event(), []

    async def _slow(audio, mime):
        started.append(mime)
        entered.set()
        await gate.wait()
        return {"text": SAID}

    notes = [asyncio.create_task(voice_note.read_voice_note(AsyncMock(return_value=OGG), _slow)) for _ in range(2)]
    await entered.wait()  # the second asked for its place before the first reached the engine
    assert len(started) == 1

    gate.set()
    await asyncio.gather(*notes)
    assert len(started) == 2


def _http(monkeypatch, target: str, *responses):
    """The shared HTTP client, answering with *responses* in turn and keeping what it was asked."""
    asked: list = []
    answers = list(responses)

    @contextlib.asynccontextmanager
    async def _tracked(method, url, **kwargs):
        asked.append((url, kwargs))
        yield answers.pop(0)

    monkeypatch.setattr(target, lambda: SimpleNamespace(tracked_request=_tracked))
    return asked


async def test_the_telegram_download_is_guarded_and_capped(monkeypatch) -> None:
    from services.telegram_bot_service import TelegramBotService

    ok = _response(b"ab", b"cde")
    ok.status = 200
    asked = _http(monkeypatch, "services.telegram_bot_service.get_http_client", ok, ok)
    service = TelegramBotService(bot_token="t")

    assert await service.download_file("voice/file_1.oga", max_bytes=5) == b"abcde"
    with pytest.raises(MediaTooLarge):
        await service.download_file("voice/file_1.oga", max_bytes=4)
    assert all(kwargs["guard_egress"] is EGRESS_POLICY for _url, kwargs in asked)


async def test_the_whatsapp_download_is_guarded_and_capped(monkeypatch) -> None:
    from services import whatsapp_service

    found = {"url": "https://media.example.test/f", "mime_type": "audio/ogg; codecs=opus", "file_size": 5}
    meta = SimpleNamespace(status=200, json=AsyncMock(return_value=found))
    media = _response(b"ab", b"cde")
    media.status, media.headers = 200, {}
    asked = _http(monkeypatch, "autobot_shared.http_client.get_http_client", meta, media, meta, media)
    monkeypatch.setattr(whatsapp_service, "_get", AsyncMock(side_effect=lambda key: None if "base" in key else "t"))

    assert (await whatsapp_service.download_whatsapp_media("m", max_bytes=5))[0] == b"abcde"
    with pytest.raises(MediaTooLarge):
        await whatsapp_service.download_whatsapp_media("m", max_bytes=4)
    assert all(kwargs["guard_egress"] is False for _url, kwargs in asked)


def _response(*chunks: bytes):
    async def _iter(_size):
        for chunk in chunks:
            yield chunk

    return SimpleNamespace(content=SimpleNamespace(iter_chunked=_iter), read=AsyncMock(return_value=b"whole"))


async def test_a_body_past_the_cap_is_refused() -> None:
    assert await read_body(_response(b"ab", b"cd"), 4) == b"abcd"
    assert await read_body(_response(), None) == b"whole"
    with pytest.raises(MediaTooLarge):
        await read_body(_response(b"ab", b"cde"), 4)


def _telegram_update(message_id: int, **voice) -> dict:
    voice = {"file_id": "v-1", "file_unique_id": "u-1", "duration": 4, "mime_type": "audio/ogg", **voice}
    message = {"message_id": message_id, "date": 1700000000, "chat": {"id": 31, "type": "private"}}
    return {"update_id": message_id, "message": {**message, "from": {"id": 7}, "voice": voice}}


@pytest.fixture
def telegram(monkeypatch):
    """The bot service, the chat pipeline and the send of the Telegram route."""
    from api import telegram_bot

    service = SimpleNamespace(
        get_file=AsyncMock(return_value={"file_id": "v-1", "file_size": len(OGG), "file_path": "voice/file_1.oga"}),
        download_file=AsyncMock(return_value=OGG),
    )
    state = SimpleNamespace(service=service, send=AsyncMock(), chat=AsyncMock(return_value=MagicMock(content="ok")))
    monkeypatch.setattr("services.telegram_bot_service.TelegramBotService.from_redis", AsyncMock(return_value=service))
    monkeypatch.setattr("api.chat.process_chat_message", state.chat)
    monkeypatch.setattr("utils.lazy_singleton.lazy_init_singleton", lambda *args: object())
    monkeypatch.setattr(telegram_bot, "send_telegram_response", state.send)
    monkeypatch.setattr(telegram_bot, "chat_history_manager_for", lambda app_state: object())
    return state


async def _telegram(update: dict) -> None:
    from api import telegram_bot

    unified = await GatewayManager().normalize_message({**update, "platform": "telegram"})
    await telegram_bot._route_to_chat_and_reply(SimpleNamespace(state=SimpleNamespace()), unified)


async def test_telegram_sends_the_agent_the_words_and_not_a_placeholder(speech, telegram) -> None:
    await _telegram(_telegram_update(101))

    content = telegram.chat.await_args.kwargs["message"].content
    assert content == f"{voice_note.TRANSCRIPT_MARK}\n{SAID}" and "attachment" not in content
    telegram.service.get_file.assert_awaited_once_with("v-1")
    assert telegram.service.download_file.await_args.args == ("voice/file_1.oga",)
    assert telegram.service.download_file.await_args.kwargs["max_bytes"] > 0
    assert telegram.send.await_args.kwargs["response_text"] == "ok"


async def test_telegram_tells_the_sender_in_the_one_reply(speech, telegram) -> None:
    speech.whisper.side_effect = RuntimeError("engine")
    await _telegram(_telegram_update(102))

    assert telegram.send.await_count == 1
    assert telegram.send.await_args.kwargs["response_text"] == (
        f"I could not read your voice note: {voice_note.REASONS['engine']}.\n\nok"
    )


async def test_telegram_tells_the_sender_when_the_agent_fails_too(speech, telegram) -> None:
    speech.whisper.side_effect = RuntimeError("engine")
    telegram.chat.side_effect = RuntimeError("no model")
    await _telegram(_telegram_update(103))

    assert telegram.send.await_args.kwargs["response_text"].startswith("I could not read your voice note")


async def test_a_declared_size_over_the_cap_is_not_downloaded(speech, telegram, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_AUDIO_UPLOAD_MAX_BYTES", "10")
    await _telegram(_telegram_update(104, file_size=11))

    telegram.service.get_file.assert_not_awaited()
    assert voice_note.REASONS["too_large"] in telegram.send.await_args.kwargs["response_text"]


async def test_a_telegram_voice_webhook_returns_while_it_is_transcribed(speech, telegram) -> None:
    gate, done = asyncio.Event(), []

    async def _turn() -> None:
        await gate.wait()
        done.append(True)

    await voice_note.telegram_webhook_turn(_telegram_update(105), _turn)
    assert done == [] and len(order.background) == 1

    gate.set()
    await asyncio.gather(*list(order.background))
    assert done == [True]


@pytest.fixture
def whatsapp(monkeypatch):
    """The media download, the chat pipeline and the send of the WhatsApp route."""
    from api import whatsapp as route

    state = SimpleNamespace(
        download=AsyncMock(return_value=(OGG, "audio/ogg; codecs=opus")),
        send=AsyncMock(),
        chat=AsyncMock(return_value=MagicMock(content="ok")),
    )
    monkeypatch.setattr("services.whatsapp_service.download_whatsapp_media", state.download)
    monkeypatch.setattr("api.chat.process_chat_message", state.chat)
    monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda request: object())
    monkeypatch.setattr("utils.lazy_singleton.lazy_init_singleton", lambda *args: object())
    monkeypatch.setattr(route, "send_whatsapp_response", state.send)
    return state


async def _whatsapp(message_id: str) -> None:
    from api import whatsapp as route
    from services.whatsapp_service import flatten_messages

    audio = {"mime_type": "audio/ogg; codecs=opus", "sha256": "x", "id": "media-1", "voice": True}
    message = {"from": "15551230000", "id": message_id, "timestamp": "1700000000", "type": "audio", "audio": audio}
    (raw,) = flatten_messages({"entry": [{"changes": [{"value": {"messages": [message]}}]}]})
    await route._handle_message(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())), raw)


async def test_whatsapp_sends_the_agent_the_words_and_not_a_placeholder(speech, whatsapp) -> None:
    await _whatsapp("wamid.voice-1")

    content = whatsapp.chat.await_args.kwargs["message"].content
    assert content == f"{voice_note.TRANSCRIPT_MARK}\n{SAID}" and "attachment" not in content
    whatsapp.download.assert_awaited_once()  # once, by the note's own fetch, under the cap
    assert whatsapp.download.await_args.kwargs["max_bytes"] > 0
    whatsapp.send.assert_awaited_once_with("15551230000", "ok")


async def test_whatsapp_tells_the_sender_when_the_download_fails(speech, whatsapp) -> None:
    whatsapp.download.return_value = (None, None)
    await _whatsapp("wamid.voice-2")

    assert voice_note.REASONS["download"] in whatsapp.send.await_args.args[1]
    assert voice_note.REASONS["download"] in whatsapp.chat.await_args.kwargs["message"].content


async def test_a_telegram_video_note_is_named_and_not_transcribed(speech, telegram) -> None:
    update = _telegram_update(106)
    update["message"]["video_note"] = update["message"].pop("voice")
    await _telegram(update)

    assert telegram.chat.await_args.kwargs["message"].content == "[video_note attachment]"
    speech.whisper.assert_not_awaited()


async def test_whatsapp_media_over_the_limit_is_still_a_turn(whatsapp) -> None:
    from api import whatsapp as route

    whatsapp.download.side_effect = MediaTooLarge()
    message = {"from": "1", "id": "wamid.big", "timestamp": "1", "type": "document", "document": {"id": "m"}}
    raw = {"platform": "whatsapp", "from": "1", "chat_id": "1", "body": "", "id": "wamid.big", "timestamp": 1}
    raw.update(message_type=message["type"], media_id="m")
    with patch.object(route, "download_whatsapp_media", whatsapp.download):
        await route._handle_message(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())), raw)

    sent = whatsapp.chat.await_args.kwargs["message"]
    assert sent.content == "[document attachment]" and "file_size" not in sent.metadata
    assert whatsapp.download.await_args.kwargs["max_bytes"] > 0


def _whatsapp_raw(message_id: str, message_type: str = "audio") -> dict:
    return {"chat_id": "15551230000", "id": message_id, "message_type": message_type, "body": ""}


async def test_a_whatsapp_voice_note_runs_behind_and_a_second_copy_is_ignored() -> None:
    gate, done = asyncio.Event(), []

    async def _turn() -> None:
        await gate.wait()
        done.append(True)

    await voice_note.whatsapp_webhook_turn(_whatsapp_raw("w-1"), _turn)
    await voice_note.whatsapp_webhook_turn(_whatsapp_raw("w-1"), _turn)
    assert done == [] and len(order.background) == 1

    gate.set()
    await asyncio.gather(*list(order.background))
    assert done == [True]


async def test_an_unreadable_token_refuses_the_request_and_runs_nothing(monkeypatch) -> None:
    unreadable = AsyncMock(side_effect=FieldDecryptionError("redis:k: unreadable"))
    monkeypatch.setattr("services.whatsapp_service.build_integration", unreadable)
    turn = AsyncMock()

    with pytest.raises(FieldDecryptionError):
        await voice_note.whatsapp_webhook_turn(_whatsapp_raw("w-2"), turn)
    await asyncio.gather(*list(order.background))
    turn.assert_not_awaited()
    assert order._chats == {} and order._held == set()


async def test_the_telegram_webhook_hands_its_update_to_the_ordered_turn(monkeypatch) -> None:
    from api import telegram_bot

    handed = AsyncMock()
    monkeypatch.setattr(telegram_bot, "telegram_webhook_turn", handed)
    app = FastAPI()
    app.include_router(telegram_bot.router)
    app.dependency_overrides[telegram_bot.verify_telegram_secret] = lambda: None
    app.dependency_overrides[telegram_bot.reject_webhook_in_polling_mode] = lambda: None

    assert TestClient(app).post("/telegram/webhook", json=_telegram_update(107)).status_code == 200
    assert handed.await_args.args[0]["update_id"] == 107


async def test_the_whatsapp_webhook_hands_each_message_to_the_ordered_turn(monkeypatch) -> None:
    from api import whatsapp as route

    handed = AsyncMock()
    monkeypatch.setattr(route, "whatsapp_webhook_turn", handed)
    monkeypatch.setattr(route, "get_whatsapp_app_secret", AsyncMock(return_value="s"))
    monkeypatch.setattr(route, "verify_webhook_signature", lambda *args: True)
    app = FastAPI()
    app.include_router(route.router)
    audio = {"mime_type": "audio/ogg; codecs=opus", "id": "media-1", "voice": True}
    message = {"from": "1", "id": "w-3", "timestamp": "1", "type": "audio", "audio": audio}
    body = {"entry": [{"changes": [{"value": {"messages": [message]}}]}]}

    assert TestClient(app).post("/whatsapp/webhook", json=body).status_code == 200
    assert handed.await_args.args[0]["id"] == "w-3"
