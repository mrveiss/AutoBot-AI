# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One limit on the length of a text to speak, on the routes and on the voice connection (#24405)."""

import pytest

from testkit.speech_routes import LIMIT, answers, post, speech

_ROUTES = ["speak", "synthesize", "clone-voice"]


@pytest.mark.parametrize("route", _ROUTES)
def test_a_text_at_the_limit_is_spoken(route, fixture_wav) -> None:
    with speech(fixture_wav) as (client, _, _):
        assert post(client, fixture_wav, route, "x" * LIMIT).status_code == 200


@pytest.mark.parametrize("route", _ROUTES)
def test_a_text_above_the_limit_is_refused_before_any_work(route, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, attested):
        response = post(client, fixture_wav, route, "x" * (LIMIT + 1))

    assert response.status_code == 413, response.text
    assert "voice.text_too_long" in response.text and f"{LIMIT} characters" in response.text
    tts.synthesize.assert_not_awaited()
    tts.stream_or_synthesize.assert_not_called()
    tts.clone_voice.assert_not_awaited()
    attested.assert_not_awaited()


def test_the_page_is_told_the_limit(fixture_wav) -> None:
    with speech(fixture_wav) as (client, _, _):
        assert client.get("/api/voice/limits").json() == {"max_text_chars": LIMIT}


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_speaks_a_text_at_the_limit(kind, fixture_wav) -> None:
    with speech(fixture_wav) as (client, _, _), client.websocket_connect("/api/voice/stream") as socket:
        seen = answers(socket, kind, "x" * LIMIT)

    assert [message["type"] for message in seen] == ["tts_start", "tts_audio", "tts_end"]


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_refuses_and_ends_a_text_above_the_limit(kind, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _), client.websocket_connect("/api/voice/stream") as socket:
        seen = answers(socket, kind, "x" * (LIMIT + 1))

    assert [message["type"] for message in seen] == ["error", "tts_end"]
    assert seen[0]["code"] == "voice.text_too_long" and f"{LIMIT} characters" in seen[0]["message"]
    tts.stream_or_synthesize.assert_not_called()
