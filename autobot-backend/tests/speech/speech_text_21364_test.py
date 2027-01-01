# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The text the speech engine gets, on the routes and on the voice connection (#21364)."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from services import speech_output, speech_text
from testkit.speech_routes import answers, post, speech

_FIXTURE = Path(__file__).resolve().parents[3] / "autobot-frontend/src/utils/__tests__/fixtures/speechShaping.json"
_CASES = json.loads(_FIXTURE.read_text(encoding="utf-8"))["cases"]
_EN = speech_text.placeholders("en")
_RAW = "## Hi\n**see** www.x.io\n```\nrm\n```"
_SPOKEN = "Hi see a link"


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_the_shared_cases_are_shaped_alike_from_the_reply_and_from_the_page(case) -> None:
    for text in (case["text"], case["page"]):
        assert speech_text.shape(text, _EN) == case["spoken"]


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_shaping_a_shaped_text_changes_nothing(case) -> None:
    assert speech_text.shape(case["spoken"], _EN) == case["spoken"]


@pytest.mark.parametrize(
    "text", ["_src/app/main.py_", "~~~ x", "1. # Title", "> - **note**", "see\r\n```\r\nrm\r\n```"]
)
def test_one_mark_uncovering_another_is_settled(text) -> None:
    once = speech_text.shape(text, _EN)

    assert speech_text.shape(once, _EN) == once


def test_an_indented_first_line_is_said_and_a_block_after_a_blank_line_is_not() -> None:
    assert speech_text.shape("    Hello there.", _EN) == "Hello there."
    assert speech_text.shape("    Hello there.\n    And again.", _EN) == "Hello there. And again."
    assert speech_text.shape("\n    secret()", _EN) == ""


def test_the_words_are_the_request_language_s() -> None:
    assert speech_text.shape("Skat www.x.io", speech_text.placeholders("lv-LV")) == "Skat saite"


@pytest.mark.parametrize("language", ["sv", "", "not a language"])
def test_a_language_without_words_keeps_urls_and_paths_and_says_so_once(language) -> None:
    speech_text._say_no_words.cache_clear()
    with patch.object(speech_text.logger, "info") as said:
        words = [speech_text.placeholders(language) for _ in range(3)]

    assert words == [None, None, None]
    assert speech_text.shape("**See** www.x.io and src/a.py", None) == "See www.x.io and src/a.py"
    said.assert_called_once()


def test_words_that_would_pass_the_limit_are_not_used() -> None:
    text = "a.py b.py"

    with patch.object(speech_output, "MAX_TEXT_CHARS", len(text)):
        assert speech_output.spoken_text(text, "en") == text


@pytest.mark.parametrize("route", ["speak", "synthesize"])
def test_a_route_gives_the_engine_the_prepared_text(route, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _), patch.object(speech_output, "MAX_TEXT_CHARS", 200):
        assert client.post(f"/api/voice/{route}", data={"text": _RAW, "language": "en"}).status_code == 200

    assert tts.synthesize.await_args.args == (_SPOKEN,)


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_gives_the_engine_the_same_text_and_echoes_what_was_sent(kind, fixture_wav) -> None:
    frame = {"type": kind, "text": _RAW, "language": "en", "sentence_id": "s1"}
    with speech(fixture_wav) as (client, tts, _), patch.object(speech_output, "MAX_TEXT_CHARS", 200):
        with client.websocket_connect("/api/voice/stream") as socket:
            socket.send_json(frame)
            seen = [socket.receive_json()]
            while seen[-1]["type"] != "tts_end":
                seen.append(socket.receive_json())

    assert tts.stream_or_synthesize.call_args.args == (_SPOKEN,)
    assert next(m for m in seen if m["type"] == "tts_start")["text"] == _RAW


@pytest.mark.parametrize("route", ["speak", "synthesize", "clone-voice"])
def test_a_route_answers_only_symbols_with_silence_and_asks_the_engine_for_nothing(route, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _):
        response = post(client, fixture_wav, route, "--- ***")

    assert response.status_code == 200 and response.content[:4] == b"RIFF"
    tts.synthesize.assert_not_awaited()
    tts.clone_voice.assert_not_awaited()


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_ends_only_symbols_without_an_error(kind, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _), client.websocket_connect("/api/voice/stream") as socket:
        seen = answers(socket, kind, "--- ***")

    assert [message["type"] for message in seen] == ["tts_start", "tts_audio", "tts_end"]
    tts.stream_or_synthesize.assert_not_called()
