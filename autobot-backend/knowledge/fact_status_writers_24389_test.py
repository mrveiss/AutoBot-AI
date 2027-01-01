# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24389: what is noted about a fact's vector never brings back the hash of a fact deleted meanwhile."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

from background_vectorization import BackgroundVectorizer
from knowledge.facts import FactsMixin

_STORED = pytest.mark.parametrize("stored", [False, True], ids=["deleted", "contrast-stored"])


class _KB(FactsMixin):
    def __init__(self, stored: bool) -> None:
        self.server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=self.server)
        if stored:
            self.redis_client.hset("fact:f1", mapping={"content": "text", "metadata": "{}"})
        self._record_vector_observation = AsyncMock()

    def redis(self):
        return fakeredis.aioredis.FakeRedis(server=self.server, decode_responses=True)


def _status(kb: _KB) -> bytes | None:
    return kb.redis_client.hget("fact:f1", "vectorization_status")


@_STORED
async def test_a_failed_vectorization_is_noted_only_on_a_hash_that_is_there(stored) -> None:
    kb = _KB(stored)

    await kb._record_failed_vectorization("f1", "no embedding")

    assert (kb.redis_client.exists("fact:f1"), _status(kb)) == ((1, b"failed") if stored else (0, None))


@_STORED
async def test_a_successful_vectorization_is_noted_only_on_a_hash_that_is_there(stored) -> None:
    kb = _KB(stored)

    await kb._mark_vectorization_succeeded("f1")

    assert (kb.redis_client.exists("fact:f1"), _status(kb)) == ((1, b"completed") if stored else (0, None))


@_STORED
async def test_the_reconciler_notes_completion_only_on_a_hash_that_is_there(stored) -> None:
    kb = _KB(stored)

    await BackgroundVectorizer()._mark_vectorization_complete(kb, "fact:f1")

    assert (kb.redis_client.exists("fact:f1"), _status(kb)) == ((1, b"completed") if stored else (0, None))


async def test_sharing_a_fact_deleted_meanwhile_writes_no_hash(monkeypatch) -> None:
    kb = _KB(True)
    kb.ensure_initialized = MagicMock()
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))  # the delete took the row

    async def _share_as_it_is_deleted(fact_id: str, user_ids: list, fact_metadata: dict) -> dict:
        kb.redis_client.delete("fact:%s" % fact_id)
        return fact_metadata

    kb.redis_client.hset("fact:f1", "metadata", json.dumps({"owner_id": "u1"}))
    kb.ownership_manager = SimpleNamespace(share_fact=_share_as_it_is_deleted)

    with pytest.raises(ValueError, match="not found"):
        await kb._share_single_fact("f1", ["u2"], "u1")
    assert not kb.redis_client.exists("fact:f1")
