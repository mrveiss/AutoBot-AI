# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Wake word settings are saved once and seen by every worker (#20976).

A "worker" here is its own detector and its own Redis client over one server.
"""

from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_middleware
from api.wake_word import router
from auth_middleware import check_admin_permission
from services import wake_word_store
from services.wake_word_matching import WakeWordRefused, add_word, normalize_text
from services.wake_word_service import WakeWordDetector, get_wake_word_detector, reset_wake_word_detector

_BASE = "/api/wake_word"


def _store(server) -> wake_word_store.WakeWordStore:
    async def _client():
        return fakeredis.aioredis.FakeRedis(server=server)

    return wake_word_store.WakeWordStore(_client)


def _unreadable_store() -> wake_word_store.WakeWordStore:
    async def _client():
        raise ConnectionError("redis down")

    return wake_word_store.WakeWordStore(_client)


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def client(server, monkeypatch):
    monkeypatch.setattr(wake_word_store, "_STORE", _store(server))
    app = FastAPI()
    app.include_router(router, prefix=_BASE)
    app.dependency_overrides[check_admin_permission] = lambda: True
    # The changing routes call the check themselves when no SLM permission is sent.
    monkeypatch.setattr(auth_middleware, "check_admin_permission", AsyncMock(return_value=True))
    reset_wake_word_detector()
    yield TestClient(app)
    reset_wake_word_detector()


def _detected(client, text: str) -> bool:
    return client.post(f"{_BASE}/check", json={"text": text}).json()["detected"]


@pytest.mark.asyncio
async def test_two_workers_see_one_change(server):
    first, second = WakeWordDetector(), WakeWordDetector()
    await _store(server).update(first, lambda config: add_word(config.wake_words, "computer"))
    await _store(server).update(first, lambda config: setattr(config, "enabled", False))

    await _store(server).refresh(second)

    assert "computer" in second.get_wake_words()
    assert second.config.enabled is False


def test_a_change_survives_the_detector_being_created_again(client):
    assert client.post(f"{_BASE}/words", json={"wake_word": "Computer!"}).status_code == 200
    assert client.post(f"{_BASE}/disable").status_code == 200

    reset_wake_word_detector()

    assert "computer" in client.get(f"{_BASE}/words").json()["wake_words"]
    assert client.get(f"{_BASE}/config").json()["enabled"] is False
    assert _detected(client, "computer") is False


@pytest.mark.parametrize("words", [[], ["?!"], ["a"], ["x" * 51]])
def test_put_refuses_what_post_and_delete_refuse(client, words):
    before = client.get(f"{_BASE}/words").json()["wake_words"]

    assert client.put(f"{_BASE}/config", json={"wake_words": words}).status_code == 400
    assert client.get(f"{_BASE}/words").json()["wake_words"] == before


def test_put_stores_words_in_one_form(client):
    response = client.put(f"{_BASE}/config", json={"wake_words": ["Hey,  Computer", "hey computer"]})

    assert response.status_code == 200, response.text
    assert response.json()["config"]["wake_words"] == ["hey computer"]


def test_the_last_word_stays_and_a_missing_one_is_not_found(client):
    assert client.delete(f"{_BASE}/words/nothing").status_code == 404
    client.put(f"{_BASE}/config", json={"wake_words": ["computer"]})
    assert client.delete(f"{_BASE}/words/computer").status_code == 400


@pytest.mark.parametrize("text", ["Hey, AutoBot.", "OK... autobot!", "hey - auto-bot"])
def test_punctuation_does_not_hide_a_two_word_phrase(client, text):
    client.put(f"{_BASE}/config", json={"wake_words": ["hey autobot", "ok autobot"]})

    assert _detected(client, text) is True


def test_marks_of_non_latin_scripts_stay_inside_their_word():
    assert normalize_text("\u0928\u092e\u0938\u094d\u0924\u0947!") == "\u0928\u092e\u0938\u094d\u0924\u0947"
    with pytest.raises(WakeWordRefused):
        add_word([], "...")


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/check", {"text": "hey autobot"}),
        ("GET", "/config", None),
        ("POST", "/enable", None),
        ("POST", "/disable", None),
        ("POST", "/words", {"wake_word": "computer"}),
    ],
)
def test_an_unreadable_store_is_said_and_changes_nothing(client, monkeypatch, method, path, body):
    assert client.post(f"{_BASE}/disable").status_code == 200
    detector = get_wake_word_detector()
    monkeypatch.setattr(wake_word_store, "_STORE", _unreadable_store())

    response = client.request(method, f"{_BASE}{path}", json=body)

    assert response.status_code == 503, response.text
    assert detector.config.enabled is False


def test_an_unreadable_store_is_logged(client, monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(wake_word_store, "logger", log)
    monkeypatch.setattr(wake_word_store, "_STORE", _unreadable_store())

    client.post(f"{_BASE}/check", json={"text": "hey autobot"})

    assert "could not be read" in log.error.call_args.args[0]
