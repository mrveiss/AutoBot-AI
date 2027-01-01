# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for BulkOperationsMixin.cleanup() — #10750 E1.

Verifies:
- cleanup() accepts all kwargs the endpoint sends (no TypeError regression)
- dry_run=True returns issues_found + issues_details, fixes_applied=None
- dry_run=False returns fixes_applied, issues_details=None
- Empty KB returns zeroed counts

``knowledge.bulk`` is imported directly; it needs no stubbing (#13361).
"""

from __future__ import annotations

import json
import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from knowledge.bulk import BulkOperationsMixin

# #13361: eleven ``sys.modules`` stubs used to stand here — the eight
# ``llama_index.*`` names, ``chromadb``, ``redis`` and ``redis.asyncio`` — all
# installed at import time and never removed, so they escaped into every module
# collected after this one.  None of them was needed: ``knowledge/bulk.py``
# imports only ``autobot_shared`` at module level and keeps ``redis``/``aioredis``
# under ``if TYPE_CHECKING``, while all three packages are hard requirements and
# therefore importable for real.
#
# The two lines after the stub loop were the damaging ones and no ``sys.modules``
# guard could see them: ``setdefault`` returns the REAL ``redis`` module whenever
# an earlier import already loaded it, and the code then rebound
# ``redis.RedisError`` to bare ``Exception`` and ``redis.Redis`` /
# ``redis.asyncio.Redis`` to ``MagicMock`` on that real module, permanently, for
# every test in the session.  See the PR for the four provider tests whose
# runtime silently depended on it.


# ---------------------------------------------------------------------------
# Fake composed KB that drives BulkOperationsMixin without a real Redis
# ---------------------------------------------------------------------------


class _FakeKB(BulkOperationsMixin):
    """Minimal KB stub exercising cleanup() with controllable in-memory data."""

    def __init__(self, facts: list[dict], tags: list[dict]) -> None:
        """
        Args:
            facts: List of {key, content, metadata_raw} dicts representing Redis hashes.
            tags:  List of {tag, fact_count} dicts for list_all_tags result.
        """
        self._facts = facts
        self._tags = tags
        self.redis_client = MagicMock()
        self._deleted: list[str] = []
        self._updated: list[tuple[str, dict]] = []
        self._tags_deleted: list[str] = []

    # ---- what the composed class would provide ----

    async def delete_tag_globally(self, tag: str) -> dict:
        self._tags_deleted.append(tag)
        # Remove from internal list so repeated calls work correctly
        self._tags = [t for t in self._tags if t["tag"] != tag]
        return {"success": True}

    async def bulk_delete(self, listed: dict[str, str]) -> dict:
        self._deleted.extend(listed)
        return {"status": "success", "deleted_ids": list(listed), "left_ids": [], "failed_ids": []}

    async def serve_what_is_stored(self, fact_id: str) -> None:
        self._updated.append(fact_id)

    def redis(self):
        return types.SimpleNamespace(hget=AsyncMock(return_value=None))

    def _schedule_bm25_refresh(self) -> None:
        pass

    # ---- Redis mock wired to self._facts ----

    def _setup_redis(self) -> None:
        """Wire the key scan and the pipelines to the facts and tags given."""
        pairs = {f["key"]: [f.get("content", "").encode(), f.get("metadata_raw", "").encode()] for f in self._facts}
        counts = {f"tag:{t['tag']}": t["fact_count"] for t in self._tags}
        self.redis_client.scan_iter.side_effect = lambda match, count: list(pairs if match == "fact:*" else counts)

        def _pipeline():
            replies: list = []
            pipe = MagicMock()
            pipe.hmget.side_effect = lambda key, *names: replies.append(pairs[key])
            pipe.scard.side_effect = lambda key: replies.append(counts[key])
            pipe.execute.side_effect = lambda: replies
            return pipe

        self.redis_client.pipeline.side_effect = _pipeline
        self.redis_client.hget.return_value = "{}"
        self.redis_client.scard.side_effect = counts.get


@pytest.fixture(autouse=True)
def durable_rows(monkeypatch):
    """Every fact has a durable row with no text of its own, so Redis alone decides what is empty."""

    async def _load(fact_id):
        return {"content": "", "metadata": {}}

    async def _recorded(fact_ids):
        return set(fact_ids)

    monkeypatch.setattr("knowledge.fact_store.load_fact", _load)
    monkeypatch.setattr("knowledge.fact_store.existing_fact_ids", _recorded)


#: Everything the fake knowledge bases below can offer, so each apply test sees its own entry approved.
_APPROVED = {"empty_facts": {"empty1": "print"}, "malformed_metadata": ["bad-meta"], "orphaned_tags": ["dead-tag"]}


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _make_kb(facts=None, tags=None) -> _FakeKB:
    kb = _FakeKB(facts or [], tags or [])
    kb._setup_redis()
    return kb


# ---------------------------------------------------------------------------
# Tests — dry_run=True (default)
# ---------------------------------------------------------------------------


class TestCleanupDryRun:
    @pytest.mark.asyncio
    async def test_empty_kb_returns_zero_counts(self):
        kb = _make_kb()
        result = await kb.cleanup(dry_run=True)

        assert result["status"] == "success"
        assert result["dry_run"] is True
        assert result["issues_found"] == {"empty_facts": 0, "orphaned_tags": 0, "malformed_metadata": 0}
        assert result["fixes_applied"] is None

    @pytest.mark.asyncio
    async def test_detects_empty_content_fact(self):
        kb = _make_kb(facts=[{"key": "fact:abc", "content": "  ", "metadata_raw": "{}"}])
        result = await kb.cleanup(remove_empty=True, dry_run=True)

        assert result["issues_found"]["empty_facts"] == 1
        assert "abc" in result["issues_details"]["empty_fact_ids"]
        assert result["fixes_applied"] is None

    @pytest.mark.asyncio
    async def test_detects_orphaned_tag(self):
        kb = _make_kb(tags=[{"tag": "stale-tag", "fact_count": 0}])
        result = await kb.cleanup(remove_orphaned_tags=True, dry_run=True)

        assert result["issues_found"]["orphaned_tags"] == 1
        assert "stale-tag" in result["issues_details"]["orphaned_tag_names"]

    @pytest.mark.asyncio
    async def test_detects_malformed_metadata(self):
        kb = _make_kb(facts=[{"key": "fact:xyz", "content": "hello", "metadata_raw": "not-json!!"}])
        result = await kb.cleanup(fix_metadata=True, dry_run=True)

        assert result["issues_found"]["malformed_metadata"] == 1
        assert "xyz" in result["issues_details"]["malformed_fact_ids"]

    @pytest.mark.asyncio
    async def test_dry_run_does_not_mutate(self):
        kb = _make_kb(
            facts=[{"key": "fact:e1", "content": "", "metadata_raw": "bad"}],
            tags=[{"tag": "ghost", "fact_count": 0}],
        )
        await kb.cleanup(remove_empty=True, remove_orphaned_tags=True, fix_metadata=True, dry_run=True)

        assert kb._deleted == []
        assert kb._updated == []
        assert kb._tags_deleted == []

    @pytest.mark.asyncio
    async def test_accepts_all_endpoint_kwargs_no_type_error(self):
        """Regression: the old signature raised TypeError on these kwargs."""
        kb = _make_kb()
        # Must not raise — this is the exact call the endpoint makes
        result = await kb.cleanup(
            remove_empty=True,
            remove_orphaned_tags=True,
            fix_metadata=True,
            dry_run=True,
        )
        assert result["status"] == "success"


# ---------------------------------------------------------------------------
# Tests — dry_run=False (apply fixes)
# ---------------------------------------------------------------------------


class TestCleanupApplyFixes:
    @pytest.mark.asyncio
    async def test_removes_empty_facts(self):
        kb = _make_kb(facts=[{"key": "fact:empty1", "content": "", "metadata_raw": "{}"}])
        result = await kb.cleanup(remove_empty=True, dry_run=False, approved=_APPROVED)

        assert "empty1" in kb._deleted
        assert result["fixes_applied"]["empty_facts_removed"] == 1
        assert result["issues_details"] is None

    @pytest.mark.asyncio
    async def test_removes_orphaned_tags(self):
        kb = _make_kb(tags=[{"tag": "dead-tag", "fact_count": 0}])
        result = await kb.cleanup(remove_orphaned_tags=True, dry_run=False, approved=_APPROVED)

        assert "dead-tag" in kb._tags_deleted
        assert result["fixes_applied"]["orphaned_tags_removed"] == 1

    @pytest.mark.asyncio
    async def test_fixes_malformed_metadata(self):
        kb = _make_kb(facts=[{"key": "fact:bad-meta", "content": "some content", "metadata_raw": "{bad json"}])
        result = await kb.cleanup(fix_metadata=True, dry_run=False, approved=_APPROVED)

        assert "bad-meta" in kb._updated
        assert result["fixes_applied"]["metadata_fixed"] == 1

    @pytest.mark.asyncio
    async def test_valid_metadata_not_touched(self):
        kb = _make_kb(facts=[{"key": "fact:ok", "content": "content", "metadata_raw": json.dumps({"k": "v"})}])
        result = await kb.cleanup(fix_metadata=True, dry_run=False, approved=_APPROVED)

        assert kb._updated == []
        assert result["fixes_applied"]["metadata_fixed"] == 0


@pytest.mark.asyncio
async def test_applying_without_an_approved_list_changes_nothing():
    kb = _make_kb(
        facts=[{"key": "fact:empty1", "content": "", "metadata_raw": "{bad"}], tags=[{"tag": "t", "fact_count": 0}]
    )

    result = await kb.cleanup(dry_run=False)

    assert result["status"] == "error"
    assert (kb._deleted, kb._updated, kb._tags_deleted) == ([], [], [])


@pytest.mark.asyncio
async def test_applying_touches_only_the_approved_entries():
    kb = _make_kb(facts=[{"key": f"fact:{i}", "content": "", "metadata_raw": "{}"} for i in ("seen", "new")])

    result = await kb.cleanup(dry_run=False, approved={"empty_facts": {"seen": "print", "gone": "print"}})

    assert kb._deleted == ["seen"]
    assert result["fixes_applied"]["empty_facts_removed"] == 1


@pytest.mark.asyncio
async def test_a_failed_read_is_an_error_not_an_empty_answer():
    kb = _make_kb()
    kb.redis_client.scan_iter.side_effect = ConnectionError("down")

    assert (await kb.cleanup(dry_run=True))["status"] == "error"
