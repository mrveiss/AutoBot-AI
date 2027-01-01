# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /api/wake_word/check`` tested through the route itself (#16247).

``services/wake_word_detection_test.py::TestMatchTextHasNoSideEffects`` proves
that ``match_text`` is side-effect free, but it calls ``match_text`` directly.
If the route were pointed back at the stateful ``check_text_for_wake_word``,
those tests would still pass. These tests go through the route instead, and
check two things:

- the shared detector's cooldown and stats are untouched after ``/check``;
- the response discloses only the verdict and the confidence, per the owner
  ruling on #16247.
"""

from unittest.mock import AsyncMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import wake_word
from api.wake_word import router
from services import wake_word_store
from services.wake_word_service import get_wake_word_detector, reset_wake_word_detector
from testkit.canonical_gate import install_canonical_resolver, no_user_middleware

_MATCHING = "hey autobot"  # one of WakeWordConfig's default wake words


@pytest.fixture(autouse=True)
def _empty_settings_store(monkeypatch):
    """``/check`` reads the saved settings (#20976): give it an empty store, so the defaults apply."""
    server = fakeredis.FakeServer()

    async def _client():
        return fakeredis.aioredis.FakeRedis(server=server)

    monkeypatch.setattr(wake_word_store, "_STORE", wake_word_store.WakeWordStore(_client))


@pytest.fixture(autouse=True)
def _anonymous(monkeypatch):
    """Nobody is signed in, unless a test says otherwise."""
    monkeypatch.setattr(wake_word, "resolve_human_user", AsyncMock(return_value=None))


@pytest.fixture
def detector():
    """A fresh process-wide detector, the one the route uses, reset again afterwards."""
    reset_wake_word_detector()
    yield get_wake_word_detector()
    reset_wake_word_detector()


def _check(text: str):
    app = FastAPI()
    app.include_router(router, prefix="/api/wake_word")
    return TestClient(app).post("/api/wake_word/check", json={"text": text})


def _state(detector) -> tuple:
    """Everything a /check call must not change."""
    return dict(vars(detector.stats)), detector._cooldown_end_time


def test_check_discloses_only_the_verdict_and_the_confidence(detector):
    response = _check(_MATCHING)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"detected", "confidence"}, f"/check disclosed more than the ruling allows: {sorted(body)}"
    assert body["detected"] is True


def test_a_non_matching_check_has_the_same_shape(detector):
    body = _check("good morning").json()
    assert set(body) == {"detected", "confidence"}
    assert body["detected"] is False


def test_check_leaves_the_shared_detector_untouched(detector):
    before = _state(detector)
    first = _check(_MATCHING).json()
    second = _check(_MATCHING).json()
    assert _state(detector) == before, "POST /check changed the shared detector's stats or cooldown"
    # No cooldown was started, so the second call still detects.
    assert first["detected"] is True and second["detected"] is True


def test_the_stateful_path_does_change_it(detector):
    """The contrast case: the comparison above can fail.

    If the route called ``check_text_for_wake_word`` instead of ``match_text``,
    the state snapshot would differ, as it does here.
    """
    before = _state(detector)
    assert detector.check_text_for_wake_word(_MATCHING) is not None
    assert _state(detector) != before


def _sign_in(monkeypatch):
    monkeypatch.setattr(wake_word, "resolve_human_user", AsyncMock(return_value={"username": "someone"}))


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("Hey, AutoBot. Turn on the lights!", "Turn on the lights!"),
        ("hey auto bot what time is it", "what time is it"),
        ("Hey AutoBot, what is the file called?", "what is the file called?"),
        ("Hey AutoBot.", ""),
    ],
)
def test_a_signed_in_person_gets_what_follows_the_wake_word(detector, monkeypatch, text, command):
    _sign_in(monkeypatch)

    body = _check(text).json()

    assert body["detected"] is True
    assert body["command"] == command
    assert body["addressed"] is True and body["enabled"] is True
    assert set(body) == {"detected", "confidence", "enabled", "addressed", "command", "first_sentence"}


def test_a_signed_in_miss_says_only_that_the_wake_word_is_on(detector, monkeypatch):
    _sign_in(monkeypatch)

    body = _check("good morning").json()

    assert body == {"detected": False, "confidence": 0.0, "enabled": True, "addressed": False}


def test_a_signed_in_person_is_told_the_wake_word_is_off(detector, monkeypatch):
    _sign_in(monkeypatch)

    async def _switched_off(found):
        found.disable()
        return found

    monkeypatch.setattr(wake_word, "_saved_detector", lambda: _switched_off(detector))

    body = _check(_MATCHING).json()

    assert body == {"detected": False, "confidence": 0.0, "enabled": False, "addressed": False}


def test_a_refused_sign_in_is_answered_as_anonymous(detector, monkeypatch):
    monkeypatch.setattr(wake_word, "resolve_human_user", AsyncMock(side_effect=HTTPException(status_code=401)))

    body = _check(_MATCHING).json()

    assert set(body) == {"detected", "confidence"}


def test_a_long_spoken_turn_is_checked(detector, monkeypatch):
    _sign_in(monkeypatch)

    response = _check("hey autobot " + "word " * 600)

    assert response.status_code == 200, response.text
    assert response.json()["detected"] is True


def _use_words(detector, *words):
    """Settings with these wake words, as ``/check`` will read them."""

    async def _found():
        detector.config.wake_words = list(words)
        return detector

    return _found


@pytest.mark.parametrize("words", [("computer", "hey autobot"), ("hey autobot", "computer")])
def test_the_cut_follows_the_phrase_that_comes_first_in_the_text(detector, monkeypatch, words):
    _sign_in(monkeypatch)
    monkeypatch.setattr(wake_word, "_saved_detector", _use_words(detector, *words))

    body = _check("Hey AutoBot, restart my computer now").json()

    assert body["command"] == "restart my computer now"


def test_the_longest_phrase_wins_at_one_place(detector, monkeypatch):
    _sign_in(monkeypatch)
    monkeypatch.setattr(wake_word, "_saved_detector", _use_words(detector, "autobot", "autobot please"))

    assert _check("AutoBot please, lights").json()["command"] == "lights"


@pytest.mark.parametrize(
    ("text", "command"),
    [("コンピュータ電気をつけて", "電気をつけて"), ("はい。コンピュータ、電気をつけて", "電気をつけて")],
)
def test_a_script_without_spaces_is_cut_at_the_end_of_the_phrase(detector, monkeypatch, text, command):
    _sign_in(monkeypatch)
    monkeypatch.setattr(wake_word, "_saved_detector", _use_words(detector, "コンピュータ"))

    assert _check(text).json()["command"] == command


@pytest.mark.parametrize(
    "text",
    ["I told him autobot can do it", "What time is it, AutoBot?", "Autobot's status is green", "autobots rule"],
)
def test_a_phrase_that_opens_no_sentence_addresses_nobody(detector, monkeypatch, text):
    _sign_in(monkeypatch)

    body = _check(text).json()

    assert body["addressed"] is False
    assert "command" not in body


@pytest.mark.parametrize(
    ("text", "command"),
    [("Um, uh, hey AutoBot, lights", "lights"), ("It is late. AutoBot, lights", "lights"), ("Ok AutoBot!", "")],
)
def test_a_sentence_may_open_with_the_phrase_after_hesitation(detector, monkeypatch, text, command):
    _sign_in(monkeypatch)

    assert _check(text).json()["command"] == command


def test_a_misheard_phrase_keeps_noise_words_in_the_message(detector):
    assert _check("hey auto bot who called me").json()["detected"] is True


def test_a_longer_word_does_not_escape_the_noise_penalty(detector):
    assert _check("Autobots are called").json()["detected"] is False


@pytest.mark.parametrize(
    ("user", "keys"),
    [
        (None, {"detected", "confidence"}),
        (
            {"username": "someone", "auth_method": "api_key"},
            {"detected", "confidence", "enabled", "addressed", "command", "first_sentence"},
        ),
        ({"username": "device", "auth_method": "device_jwt"}, {"detected", "confidence"}),
    ],
)
def test_who_is_asking_is_resolved_by_the_real_resolver(detector, monkeypatch, user, keys):
    middleware = no_user_middleware()
    middleware.get_user_from_request.return_value = user
    install_canonical_resolver(monkeypatch, "api.wake_word.resolve_human_user", middleware)

    assert set(_check(_MATCHING).json()) == keys
