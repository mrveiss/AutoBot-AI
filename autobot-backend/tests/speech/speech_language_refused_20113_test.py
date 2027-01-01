# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A voice turn in a language the speech worker does not speak is refused, on the routes and the connection (#20113).

A request without a turn language is spoken as before. The speech service is stood in for.
"""

from pathlib import Path

import pytest

from testkit.speech_routes import post, speech
from voice_processing.synthesis.local_worker import WORKER_SPEECH_LANGUAGES

_REPO = Path(__file__).resolve().parents[3]
_WORKER = _REPO / "autobot-slm-backend/ansible/roles/tts-worker/templates/tts-worker.py.j2"


def _synthesize(client, **form):
    return client.post("/api/voice/synthesize", data={"text": "sveiki", **form})


@pytest.mark.parametrize("stream", ["false", "true"])
def test_a_voice_turn_in_another_language_is_refused_and_nothing_is_asked_of_the_worker(stream, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _):
        response = _synthesize(client, language="lv", turn_language="lv", stream=stream)

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "voice.language_not_supported"
    tts.synthesize.assert_not_awaited()
    tts.stream_or_synthesize.assert_not_called()


@pytest.mark.parametrize("form", [{"language": "en", "turn_language": "en"}, {"language": "lv"}, {}])
def test_a_turn_in_a_spoken_language_and_a_request_without_one_are_spoken(form, fixture_wav) -> None:
    with speech(fixture_wav) as (client, _, _):
        assert _synthesize(client, **form).status_code == 200


def test_read_aloud_and_clone_are_not_judged(fixture_wav) -> None:
    with speech(fixture_wav) as (client, _, _):
        assert post(client, fixture_wav, "speak", "sveiki").status_code == 200


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_refuses_and_ends_the_sentence(kind, fixture_wav) -> None:
    with speech(fixture_wav) as (client, tts, _), client.websocket_connect("/api/voice/stream") as socket:
        socket.send_json({"type": kind, "text": "sveiki", "turn_language": "lv", "sentence_id": "s1"})
        seen: list[dict] = []
        while not seen or seen[-1]["type"] != "tts_end":
            message = socket.receive_json()
            if message.get("sentence_id") == "s1":
                seen.append(message)

    assert [message["type"] for message in seen] == ["error", "tts_end"]
    assert seen[0]["code"] == "voice.language_not_supported"
    tts.stream_or_synthesize.assert_not_called()


def test_the_spoken_set_holds_while_the_worker_loads_no_language() -> None:
    assert WORKER_SPEECH_LANGUAGES == ("en",)
    assert "TTSModel.load_model()" in _WORKER.read_text(encoding="utf-8")
