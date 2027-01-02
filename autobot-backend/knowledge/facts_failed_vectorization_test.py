# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Regression tests for Issue #12312 — embedding failures must not silently drop
vectors during inline fact vectorization.

Asserts that when embedding generation returns an empty result, the fact is:
  - NOT reported as a success (no vector write attempted);
  - marked ``vectorization_status=failed`` on its Redis hash (queryable);
  - added to the background reconciler's pending set (retriable / auto-backfill);
  - logged at ERROR level (visible without log forensics).
"""

from __future__ import annotations

import logging
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.redis_utils import HSET_IF_EXISTS_LUA
from background_vectorization import PENDING_SET_KEY
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.facts import FactsMixin
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

# Bind the loaded module via sys.modules so patch.object targets the same dict the
# FactsMixin methods resolve module-level globals in (conftest stub-trap safe).
facts_mod = sys.modules["knowledge.facts"]


class _KB(FactsMixin):
    """Minimal FactsMixin host with the collaborators the paths under test touch."""

    def __init__(self):
        self.redis_client = MagicMock()
        self.vector_store = MagicMock()  # truthy so vectorization is attempted
        self._write_buffer = MagicMock()
        self._write_buffer.write = AsyncMock(return_value=True)


def _written(kb) -> dict:
    """The fields of the last write to a fact hash that exists."""
    fields = kb.redis_client.eval.call_args.args[3:]
    return dict(zip(fields[::2], fields[1::2]))


@pytest.mark.asyncio
async def test_record_failed_vectorization_marks_and_queues(caplog):
    kb = _KB()

    with caplog.at_level(logging.ERROR):
        await kb._record_failed_vectorization("fact-1", "embedding generation returned an empty result")

    # Queryable failed-state written to the fact hash.
    assert kb.redis_client.eval.call_args.args[:3] == (HSET_IF_EXISTS_LUA, 1, "fact:fact-1")
    mapping = _written(kb)
    assert mapping["vectorization_status"] == "failed"
    assert "empty" in mapping["vectorization_error"]
    assert mapping["vectorization_failed_at"]

    # Retriable: added to the reconciler's pending set.
    kb.redis_client.sadd.assert_called_once_with(PENDING_SET_KEY, "fact-1")

    # Visible: ERROR log names the fact.
    assert any(r.levelno >= logging.ERROR and "fact-1" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_empty_embedding_records_failure_and_skips_write(caplog):
    kb = _KB()

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", AsyncMock(return_value=[])):
        with caplog.at_level(logging.ERROR):
            await kb._vectorize_fact_in_chromadb("fact-2", "some content", {})

    # No vector was written (not a false success).
    kb._write_buffer.write.assert_not_called()
    # Failure was recorded as retriable/queryable state.
    kb.redis_client.sadd.assert_called_once_with(PENDING_SET_KEY, "fact-2")
    assert _written(kb)["vectorization_status"] == "failed"


@pytest.mark.asyncio
async def test_valid_embedding_writes_marks_completed_and_srem():
    kb = _KB()

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", AsyncMock(return_value=[0.1, 0.2, 0.3])):
        await kb._vectorize_fact_in_chromadb("fact-3", "some content", {})

    # Vector was buffered; no failure recorded.
    kb._write_buffer.write.assert_awaited_once()
    kb.redis_client.sadd.assert_not_called()
    # nit #3: success clears stale failed/pending state (KB-health accuracy).
    assert _written(kb)["vectorization_status"] == "completed"
    kb.redis_client.srem.assert_called_once_with(PENDING_SET_KEY, "fact-3")


@pytest.mark.asyncio
async def test_inline_vectorize_defaults_to_single_attempt():
    """Issue #12312: inline create must fast-fail (one embedding attempt), not the N-attempt wait."""
    kb = _KB()
    shim = AsyncMock(return_value=[0.1, 0.2, 0.3])

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", shim):
        await kb._vectorize_fact_in_chromadb("fact-4", "some content", {})

    assert shim.await_args.kwargs["max_attempts"] == 1


@pytest.mark.asyncio
async def test_reconcile_path_forwards_higher_attempt_count():
    """The on-demand/reconcile path opts into multi-attempt retry."""
    kb = _KB()
    shim = AsyncMock(return_value=[0.1, 0.2, 0.3])

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", shim):
        await kb._vectorize_fact_in_chromadb("fact-5", "some content", {}, max_attempts=3)

    assert shim.await_args.kwargs["max_attempts"] == 3


@pytest.mark.asyncio
async def test_write_buffer_rejection_records_failure(caplog):
    """nit #2: if the buffer drops a (non-empty) embedding, record a retriable failure."""
    kb = _KB()
    kb._write_buffer.write = AsyncMock(return_value=False)

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", AsyncMock(return_value=[0.1, 0.2, 0.3])):
        with caplog.at_level(logging.ERROR):
            await kb._vectorize_fact_in_chromadb("fact-6", "some content", {})

    kb.redis_client.sadd.assert_called_once_with(PENDING_SET_KEY, "fact-6")
    assert _written(kb)["vectorization_status"] == "failed"
    # No success marker written.
    kb.redis_client.srem.assert_not_called()


@pytest.mark.asyncio
async def test_a_buffer_stopped_by_a_rebind_sends_the_vector_to_its_own_store():
    """#19379: the vector was embedded with the snapshot's model, so it goes to that snapshot's store."""
    kb = _KB()
    kb._write_buffer.stopped = True
    kb._write_buffer.write = AsyncMock(return_value=False)

    with patch.object(facts_mod, "_generate_embedding_with_npu_fallback", AsyncMock(return_value=[0.1, 0.2, 0.3])):
        await kb._vectorize_fact_in_chromadb("fact-7", "some content", {})

    kb._write_buffer.write.assert_not_called()
    kb.vector_store.add.assert_called_once()
    kb.redis_client.sadd.assert_not_called()  # not recorded as a failure


# ---------------------------------------------------------------------------
# #21261: delete_fact fails closed on a vector-delete failure, counts it, and never half-deletes.
# ---------------------------------------------------------------------------

delete_mod = sys.modules["knowledge.fact_delete"]


class _DeleteKB(FactsMixin):
    """A FactsMixin host recording what the delete path did; the stores are stubs."""

    def __init__(
        self,
        vector_error: Exception | None = None,
        row_error: Exception | None = None,
        cleanup_error: Exception | None = None,
    ):
        self.vector_store = MagicMock()
        self.vector_store.delete.side_effect = vector_error
        self.row_deleted = False
        self.stats: list = []
        self._row_error = row_error
        self._cleanup_error = cleanup_error
        self.redis = MagicMock()
        self.redis_client = MagicMock()
        self.redis_client.eval.return_value = [1, None]  # the hash is taken

    def ensure_initialized(self):
        return None

    async def _read_fact_for_write(self, fact_id):
        return ({"content": "c"}, {})

    async def delete_row(self, fact_id):
        """``fact_store.delete_fact``, as :func:`_delete` puts it in."""
        if self._row_error:
            raise self._row_error
        self.row_deleted = True
        return True

    async def _cleanup_fact_mappings(self, fact_id, content, metadata):
        if self._cleanup_error:
            raise self._cleanup_error

    async def _increment_stat(self, field, amount=1):
        self.stats.append(("incr", field))

    async def _decrement_stat(self, field, amount=1):
        self.stats.append(("decr", field))

    def _schedule_bm25_refresh(self):
        return None


async def _delete(kb):
    with (
        patch.object(delete_mod, "invalidate_fact_rows") as invalidate,
        patch.object(delete_mod, "unindex_deleted_fact", AsyncMock()),
        patch("knowledge.fact_store.delete_fact", new=kb.delete_row),
        patch("knowledge.fact_store.load_fact", new=AsyncMock(return_value=None)),
        patch("knowledge.fact_store.while_stored", new=AsyncMock(return_value=False)),
    ):
        return await kb.delete_fact("f1"), invalidate


@pytest.mark.asyncio
async def test_a_vector_delete_failure_is_reported_and_the_row_is_kept():
    kb = _DeleteKB(vector_error=RuntimeError("chroma down"))

    result, invalidate = await _delete(kb)

    assert result["status"] == "error"
    assert "Vector delete failed" in result["message"]
    assert kb.row_deleted is False  # no half-delete: the fact stays findable and retryable
    assert ("decr", "total_facts") not in kb.stats
    invalidate.assert_not_called()  # nothing changed, so the cached rows are still right


@pytest.mark.asyncio
async def test_each_failed_vector_delete_is_counted_durably():
    kb = _DeleteKB(vector_error=RuntimeError("chroma down"))

    await _delete(kb)
    await _delete(kb)

    assert kb.stats.count(("incr", "vector_delete_failures")) == 2


@pytest.mark.asyncio
async def test_a_clean_delete_succeeds_counts_nothing_and_invalidates():
    kb = _DeleteKB()

    result, invalidate = await _delete(kb)

    assert result["status"] == "success"
    assert kb.row_deleted is True
    assert ("incr", "vector_delete_failures") not in kb.stats
    invalidate.assert_called_once_with(kb)


@pytest.mark.asyncio
async def test_a_row_failure_after_the_vector_went_names_that_case_and_invalidates():
    kb = _DeleteKB(row_error=RuntimeError("redis down"))

    result, invalidate = await _delete(kb)

    assert result["status"] == "error"
    assert "vector was deleted" in result["message"]
    invalidate.assert_called_once_with(kb)


@pytest.mark.asyncio
async def test_a_cleanup_failure_after_the_row_went_names_cleanup_not_the_row():
    kb = _DeleteKB(cleanup_error=RuntimeError("redis down"))

    result, invalidate = await _delete(kb)

    assert result["status"] == "error"
    assert kb.row_deleted is True
    assert "cleanup" in result["message"]
    assert "row delete failed" not in result["message"]
    assert "unsearchable until re-vectorized" not in result["message"]
    invalidate.assert_called_once_with(kb)


@pytest.mark.asyncio
async def test_the_vector_store_helper_raises_instead_of_swallowing():
    with pytest.raises(RuntimeError):
        await _DeleteKB(vector_error=RuntimeError("x"))._delete_fact_from_vector_store("f1")


class _ErrorKB:
    def __init__(self, message):
        self.message = message
        self.redis_client = MagicMock()

    async def delete_fact(self, fact_id, **kwargs):
        return {"status": "error", "message": self.message}


@pytest.mark.asyncio
async def test_retention_counts_a_kept_fact_as_an_error_not_a_skip():
    from tasks.knowledge_retention import _delete_expired_fact

    with patch("knowledge.fact_store.load_fact", new=AsyncMock(return_value=None)):
        assert await _delete_expired_fact(_expired_kb(delete_mod._VECTOR_FAILED), "f1", 40, 30) == "error"
        assert await _delete_expired_fact(_expired_kb(FACT_NOT_FOUND), "f1", 40, 30) == "skipped"


def _expired_kb(message: str) -> MagicMock:
    """A knowledge base holding one long expired fact, whose delete answers an error with *message*."""
    kb = MagicMock()
    kb.redis.return_value.hmget = AsyncMock(return_value=["c", "{}"])
    kb.redis_client.hget.return_value = "2000-01-01T00:00:00+00:00"
    kb.delete_fact_if_unchanged = AsyncMock(return_value={"status": "error", "message": message})
    return kb


@pytest.mark.asyncio
async def test_a_replaced_chunk_that_could_not_be_dropped_stops_the_ingest():
    from knowledge.document_ingest import _drop_orphans, _record_key

    failing = _ErrorKB(delete_mod._VECTOR_FAILED)
    with pytest.raises(RuntimeError, match="could not drop replaced chunk"):
        await _drop_orphans(failing, "doc", 1, {"chunks_total": "3"})
    failing.redis_client.delete.assert_not_called()

    never_stored = _ErrorKB(FACT_NOT_FOUND)  # never stored: fine
    await _drop_orphans(never_stored, "doc", 1, {"chunks_total": "3"})
    never_stored.redis_client.delete.assert_called_once_with(_record_key("doc"))


@pytest.mark.asyncio
async def test_temporal_invalidation_keeps_tracking_a_fact_that_was_not_deleted():
    from types import SimpleNamespace

    from temporal_knowledge_manager import TemporalKnowledgeManager

    job = SimpleNamespace(content_ids=["f1"], priority=SimpleNamespace(value="high"))
    manager = TemporalKnowledgeManager()
    manager.temporal_metadata["f1"] = object()
    kb = MagicMock()
    kb.delete_fact = AsyncMock(return_value={"status": "error", "message": delete_mod._VECTOR_FAILED})

    await manager.process_invalidation_job(job, kb)

    kb.delete_fact.assert_awaited_once_with("f1")
    assert "f1" in manager.temporal_metadata
    assert manager.temporal_analytics["total_invalidations"] == 0


@pytest.mark.asyncio
async def test_temporal_invalidation_untracks_a_deleted_or_absent_fact():
    from types import SimpleNamespace

    from temporal_knowledge_manager import TemporalKnowledgeManager

    job = SimpleNamespace(content_ids=["f1", "f2"], priority=SimpleNamespace(value="high"))
    manager = TemporalKnowledgeManager()
    manager.temporal_metadata.update({"f1": object(), "f2": object()})
    kb = MagicMock()
    kb.delete_fact = AsyncMock(
        side_effect=[{"status": "success"}, {"status": "error", "message": delete_mod.FACT_NOT_FOUND}]
    )

    await manager.process_invalidation_job(job, kb)

    assert kb.delete_fact.await_count == 2
    assert manager.temporal_metadata == {}
    assert manager.temporal_analytics["total_invalidations"] == 2
