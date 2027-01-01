# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech reads the personality files off the event loop, and a newer request is not overtaken (#24543)."""

import asyncio
import json
import threading
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from starlette.websockets import WebSocketState

from api.voice_stream import _handle_ws_message, _tts_queue_worker
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.eventually import eventually
from testkit.speech_routes import answers, post, speech

#: How long a held read waits before it gives up, so that a read on the loop fails the test instead of hanging it.
HOLD_SECONDS = 5


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@contextmanager
def _personalities(module, directory):
    """The real voice resolution over *directory*, with no index yet; yields (operation, on the loop) per access."""
    profile = {"id": "default", "name": "default", "voice_id": "own00001"}
    (directory / "default.json").write_text(json.dumps(profile), encoding="utf-8")
    manager = module.PersonalityManager()
    manager._dir, manager._index_path = directory, directory / "index.json"
    seen: list[tuple[str, bool]] = []
    load, save = module._load_json, module._save_json

    def _load(path):
        seen.append(("read", _on_loop()))
        return load(path)

    def _save(path, data):
        seen.append(("write", _on_loop()))
        save(path, data)

    with (
        patch.object(module, "get_personality_manager", return_value=manager),
        patch.object(module, "_load_json", _load),
        patch.object(module, "_save_json", _save),
        patch("services.speech_output.resolve_voice_id", module.resolve_voice_id),
    ):
        yield seen


def _assert_off_loop(seen) -> None:
    assert {operation for operation, _ in seen} == {"read", "write"}
    assert not any(on_loop for _, on_loop in seen)


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_a_speech_route_reads_the_personality_off_the_loop(
    real_personality_service, tmp_path, fixture_wav, route
) -> None:
    with speech(fixture_wav) as (client, tts, _), _personalities(real_personality_service, tmp_path) as seen:
        assert post(client, fixture_wav, route, "hello").status_code == 200
    _assert_off_loop(seen)
    assert tts.synthesize.await_args.kwargs["voice_id"] == "own00001"


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_voice_connection_reads_the_personality_off_the_loop(
    real_personality_service, tmp_path, fixture_wav, kind
) -> None:
    with speech(fixture_wav) as (client, _, _), _personalities(real_personality_service, tmp_path) as seen:
        with client.websocket_connect("/api/voice/stream") as socket:
            answers(socket, kind, "hello")
    _assert_off_loop(seen)


def test_a_save_that_fails_leaves_the_file_whole(real_personality_service, tmp_path) -> None:
    path = tmp_path / "index.json"
    path.write_text('{"active_id": "default"}', encoding="utf-8")
    with pytest.raises(TypeError):
        real_personality_service._save_json(path, {"active_id": "x", "profiles": object()})
    assert path.read_text(encoding="utf-8") == '{"active_id": "default"}'


class _Socket:
    client_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)

    def ended(self, sentence_id: str) -> bool:
        return {"type": "tts_end", "sentence_id": sentence_id} in self.sent


class _Client:
    def __init__(self) -> None:
        self.said: list[str] = []

    async def stream_or_synthesize(self, text, voice_id="", language=""):
        self.said.append(text)
        yield b"audio"


@contextmanager
def _held_voice():
    """Speech whose voice, for the language "lv", is read only once *release* is set."""
    entered, release, released = threading.Event(), threading.Event(), []
    client = _Client()

    def _resolve(voice_id, language):
        if language == "lv":
            entered.set()
            released.append(release.wait(HOLD_SECONDS))
        return "alba"

    with (
        patch("services.speech_output.resolve_tts_provider", return_value=client),
        patch("services.speech_output.resolve_voice_id", _resolve),
    ):
        yield client, entered, release, released
    assert released == [True]  # the loop went on while the voice was read


def _context() -> dict:
    async def _set_state(_state: str) -> None:
        return None

    return {
        "cancel_tts": asyncio.Event(),
        "tts_task": None,
        "sentence_queue": BoundedEventQueue(8, name="test sentence queue"),
        "set_state": _set_state,
        "get_state": lambda: "idle",
    }


def _frame(kind: str, text: str, language: str = "en") -> dict:
    return {"type": kind, "text": text, "language": language, "sentence_id": text}


@pytest.mark.asyncio
async def test_a_newer_speak_is_not_overtaken_by_one_whose_voice_is_still_being_read() -> None:
    socket, ctx = _Socket(), _context()
    with _held_voice() as (client, entered, release, released):
        ctx["tts_task"] = await _handle_ws_message(_frame("speak", "older", "lv"), socket, ctx)
        await eventually(entered.is_set, watch=ctx["tts_task"])
        newer = await _handle_ws_message(_frame("speak", "newer"), socket, ctx)
        release.set()
        await newer
        await eventually(lambda: released)
    assert client.said == ["newer"]


@pytest.mark.asyncio
async def test_a_barge_in_is_not_overtaken_by_a_sentence_whose_voice_is_still_being_read() -> None:
    socket, ctx = _Socket(), _context()
    with _held_voice() as (client, entered, release, released):
        ctx["queue_worker_task"] = asyncio.create_task(
            _tts_queue_worker(socket, ctx["sentence_queue"], ctx["cancel_tts"])
        )
        await _handle_ws_message(_frame("speak_sentence", "stopped", "lv"), socket, ctx)
        await eventually(entered.is_set, watch=ctx["queue_worker_task"])
        await _handle_ws_message({"type": "barge_in"}, socket, ctx)
        release.set()
        await _handle_ws_message(_frame("speak_sentence", "after"), socket, ctx)
        await eventually(lambda: socket.ended("after") and released, watch=ctx["queue_worker_task"])
        ctx["queue_worker_task"].cancel()
    assert client.said == ["after"]
