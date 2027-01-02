# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An absent fact leaves the pending set as ``missing``; a failed read never does (#21522)."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import knowledge_maintenance
from api.knowledge_organization import _delete_expired_facts
from background_vectorization import PENDING_SET_KEY, BackgroundVectorizer
from knowledge.fact_delete import FactDeleteMixin
from knowledge.fact_repair import set_digest


def _kb(hashes: list, exists: int = 0) -> MagicMock:
    """A KB whose pipeline answers ``hashes`` to the fact reads and whose EXISTS answers ``exists``."""
    pipe = AsyncMock()
    pipe.__aenter__.return_value = pipe
    pipe.execute.return_value = hashes
    redis = AsyncMock()
    redis.pipeline = MagicMock(return_value=pipe)
    redis.exists.return_value = exists
    kb = MagicMock()
    kb.redis.return_value = redis
    kb.vectorize_existing_fact = AsyncMock(return_value={"status": "success"})
    return kb


def _vectorizer(monkeypatch) -> BackgroundVectorizer:
    vectorizer = BackgroundVectorizer()
    monkeypatch.setattr(vectorizer, "_get_vectorization_status", AsyncMock(return_value=set()))
    monkeypatch.setattr(vectorizer, "_sync_pending_set", AsyncMock())
    monkeypatch.setattr(vectorizer, "_embedding_backend_answers", AsyncMock(return_value=True))
    return vectorizer


@pytest.mark.parametrize("fact_id", ["abc", "claude_code_memory:u1:slug", "gdrive:c1:file:3"])
def test_a_fact_id_survives_the_round_trip_whatever_colons_it_holds(fact_id) -> None:
    assert BackgroundVectorizer._fact_id(f"fact:{fact_id}") == fact_id


async def test_the_full_scan_leaves_out_the_families_that_are_not_fact_hashes(monkeypatch) -> None:
    vectorizer = _vectorizer(monkeypatch)
    seen = AsyncMock(return_value={"success": 0, "skipped": 0, "failed": 0, "tokens": 0, "processing_time": 0.0})
    monkeypatch.setattr(vectorizer, "_process_batch", seen)
    kb = _kb([])
    keys = ["fact:a", "fact:version:meta:1", "fact:collections:2", "fact:ext:feed:3"]
    kb._scan_redis_keys_async = AsyncMock(return_value=keys)

    await vectorizer.vectorize_pending_facts(kb)

    assert seen.await_args.args[1] == ["fact:a", "fact:ext:feed:3"]


async def test_an_absent_fact_is_removed_and_counted_as_missing(monkeypatch) -> None:
    kb = _kb([{}])

    stats = await _vectorizer(monkeypatch)._process_batch(kb, ["fact:1"])

    assert (stats["missing"], stats["failed"]) == (1, 0)
    kb.redis().srem.assert_awaited_once_with(PENDING_SET_KEY, "1")
    kb.vectorize_existing_fact.assert_not_awaited()


async def test_an_empty_read_of_a_fact_that_exists_stays_pending(monkeypatch) -> None:
    kb = _kb([{}], exists=1)

    stats = await _vectorizer(monkeypatch)._process_batch(kb, ["fact:1"])

    assert (stats["missing"], stats["failed"]) == (0, 1)
    kb.redis().srem.assert_not_awaited()


async def test_a_failed_existence_check_is_not_an_absent_fact(monkeypatch) -> None:
    kb = _kb([{}])
    kb.redis().exists.side_effect = ConnectionError("down")

    stats = await _vectorizer(monkeypatch)._process_batch(kb, ["fact:1"])

    assert (stats["missing"], stats["failed"]) == (0, 1)
    kb.redis().srem.assert_not_awaited()


async def test_a_failed_fetch_removes_nothing(monkeypatch) -> None:
    kb = _kb([])
    kb.redis().pipeline().execute.side_effect = ConnectionError("down")

    with pytest.raises(ConnectionError):
        await _vectorizer(monkeypatch)._process_batch(kb, ["fact:1"])

    kb.redis().srem.assert_not_awaited()


async def test_deleting_a_fact_removes_its_id_from_the_pending_set() -> None:
    mixin = FactDeleteMixin()
    mixin.redis_client = MagicMock()

    await mixin._cleanup_fact_mappings("f1", "", {})

    mixin.redis_client.srem.assert_any_call(PENDING_SET_KEY, "f1")


async def test_the_retention_cleanup_deletes_by_the_one_delete(monkeypatch) -> None:
    """Which also takes the id out of the pending set, as the test of the one delete's clean-up above shows."""
    kb = _kb([])
    kb.redis().hmget = AsyncMock(return_value=["text", '{"created_at": "2000-01-01T00:00:00+00:00"}'])
    kb.delete_fact_if_unchanged = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))

    assert await _delete_expired_facts(kb, ["f1"], datetime(2001, 1, 1, tzinfo=timezone.utc)) == (1, [], [])

    kb.delete_fact_if_unchanged.assert_awaited_once_with("f1", None, _skip_bm25_refresh=True)


async def test_the_orphan_cleanup_keeps_a_fact_that_changed_since_it_was_judged(monkeypatch, tmp_path) -> None:
    kb = MagicMock()
    raw = '{"source": "autobot_documentation", "file_path": "gone.md"}'
    await asyncio.to_thread((tmp_path / "kept.md").write_text, "x", encoding="utf-8")
    monkeypatch.setattr(knowledge_maintenance, "PATH", SimpleNamespace(PROJECT_ROOT=tmp_path))
    kb.redis.return_value.hmget = AsyncMock(return_value=["text", raw])
    kb.delete_fact_if_unchanged = AsyncMock(return_value={"status": "changed"})
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))
    listed = [{"fact_key": key, "file_path": "gone.md"} for key in ("fact:f1", "fact:ext:feed:2")]
    monkeypatch.setattr(knowledge_maintenance, "_scan_redis_for_orphans", lambda _client: (len(listed), listed))
    monkeypatch.setattr(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb))

    confirmation = {"confirm_count": 2, "confirm_digest": set_digest(["f1", "ext:feed:2"])}

    answer = await knowledge_maintenance.cleanup_orphaned_facts(
        admin_check=True, req=MagicMock(), dry_run=False, **confirmation
    )

    assert answer["deleted_count"] == 0
    assert [c.args[0] for c in kb.delete_fact_if_unchanged.await_args_list] == ["f1", "ext:feed:2"]
