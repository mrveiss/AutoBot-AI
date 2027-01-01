# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each user's speech terms: storage, limits, isolation, and no term in a log (#20099)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from redis.exceptions import RedisError

from media.audio import term_hint
from services import user_speech_terms as store_module
from services.user_speech_terms import (
    MAX_TERM_CHARS,
    MAX_TERMS,
    TermsRefused,
    clean_terms,
    read_terms,
    save_terms,
    terms_of,
)


@pytest.fixture
def stored(monkeypatch) -> dict:
    data: dict[str, str] = {}
    client = AsyncMock()
    client.get.side_effect = lambda key: data.get(key)
    client.set.side_effect = data.__setitem__
    client.delete.side_effect = lambda key: data.pop(key, None)
    monkeypatch.setattr(store_module, "get_async_redis_client", AsyncMock(return_value=client))
    return data


@pytest.mark.asyncio
async def test_terms_are_added_and_removed_with_the_account_preferences(stored):
    await save_terms("u1", ["  Zorblat ", "Quennix", "Zorblat"])
    assert await read_terms("u1") == ["Zorblat", "Quennix"]
    assert list(stored) == ["user:u1:preferences:speech_terms"]
    await save_terms("u1", ["Quennix"])
    assert await read_terms("u1") == ["Quennix"]
    await save_terms("u1", [])
    assert stored == {} and await read_terms("u1") == []


@pytest.mark.parametrize(
    ("terms", "code"),
    [
        (["a\nb"], "control_characters"),
        (["Zorblat\n"], "control_characters"),
        (["a\x00"], "control_characters"),
        (["a\u2028b"], "control_characters"),
        (["   "], "empty"),
        (["x" * (MAX_TERM_CHARS + 1)], "too_long"),
        (["<|endoftext|>"], "reserved"),
        ([f"t{index}" for index in range(MAX_TERMS + 1)], "too_many"),
    ],
)
def test_a_refused_list_says_why_and_carries_no_term(terms, code):
    with pytest.raises(TermsRefused) as caught:
        clean_terms(terms)
    assert caught.value.code == code and str(caught.value) == code


def test_the_limits_themselves_and_a_joiner_are_accepted():
    full = [f"t{index}" for index in range(MAX_TERMS)]
    assert clean_terms(full) == full
    assert clean_terms(["x" * MAX_TERM_CHARS, "می\u200cشود"]) == ["x" * MAX_TERM_CHARS, "می\u200cشود"]


@pytest.mark.asyncio
async def test_speech_is_hinted_with_its_own_users_terms_only(stored):
    await save_terms("u1", ["Zorblat"])
    await save_terms("u2", ["Quennix"])
    for user_id, expected in (("u1", ("Zorblat",)), ("u2", ("Quennix",)), ("u3", ()), (None, ())):
        async with terms_of(user_id):
            assert term_hint._TERMS.get() == expected
    assert term_hint._TERMS.get() == ()


@pytest.mark.asyncio
async def test_an_unreadable_store_leaves_speech_unhinted_and_logs_no_term(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(store_module, "logger", logger)
    monkeypatch.setattr(store_module, "get_async_redis_client", AsyncMock(side_effect=RedisError("Zorblat")))
    async with terms_of("u1"):
        assert term_hint._TERMS.get() == ()
    assert "Zorblat" not in str(logger.mock_calls)
