# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``delete_selected_facts`` deletes what is still as listed, and keeps the collections true (#21886, #21383).

The knowledge base is the one of ``selected_delete_support_test``: real mixins over stores in memory. Its checked
delete carries the production cache wrapper, so the retrieval-cache bump on this path is the real wrapper's.
"""

from unittest.mock import AsyncMock

import pytest

from knowledge import retrieval_invalidation
from knowledge.retrieval_invalidation import WRITE_ENTRY_POINTS, invalidates_retrieval_caches
from knowledge.selected_delete_support_test import KnowledgeBase

CHECKED_DELETE = next(e for e in WRITE_ENTRY_POINTS if e.qualname == "KnowledgeBase.delete_fact_if_unchanged")


class _WrappedKB(KnowledgeBase):
    """With the production wrapper on the one write the mixin ends in."""

    delete_fact_if_unchanged = invalidates_retrieval_caches(CHECKED_DELETE.reason)(
        KnowledgeBase.delete_fact_if_unchanged
    )


@pytest.fixture
def kb(monkeypatch):
    """f1: no collection. f2: in c1 and c2. f3: in c1 only. f4: durable row only, its Redis projection is gone."""
    base = _WrappedKB(["f1", "f2", "f3", "f4"], {"c1": {"f2", "f3"}, "c2": {"f2"}})
    del base.hashes["fact:f4"]
    monkeypatch.setattr("knowledge.fact_store.load_fact", base.load_fact)
    base.bump = AsyncMock()
    monkeypatch.setattr(retrieval_invalidation, "invalidate_retrieval_caches", base.bump)
    return base


@pytest.mark.asyncio
async def test_a_fact_in_no_collection_is_deleted_and_nothing_else(kb):
    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1"]))

    assert result["deleted_ids"] == ["f1"] == kb.deleted
    assert kb.facts == {"f2", "f3", "f4"} and kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}


@pytest.mark.asyncio
async def test_a_fact_in_two_collections_leaves_both_with_the_right_membership_and_count(kb):
    await kb.delete_selected_facts(await kb.fact_fingerprints(["f2"]))

    assert kb.deleted == ["f2"] and kb.collections == {"c1": {"f3"}, "c2": set()}
    assert (kb.hashes["collection:c1"]["fact_count"], kb.hashes["collection:c2"]["fact_count"]) == (1, 0)
    assert "fact:collections:f2" not in kb.sets


@pytest.mark.asyncio
async def test_a_fact_whose_projection_is_missing_but_whose_row_exists_is_listed_and_deleted(kb):
    listed = await kb.fact_fingerprints(["f4", "nope"])

    assert list(listed) == ["f4"]
    assert (await kb.delete_selected_facts(listed))["deleted_ids"] == ["f4"] and "f4" not in kb.rows


@pytest.mark.asyncio
async def test_a_row_that_changed_while_its_projection_is_missing_is_left(kb):
    listed = await kb.fact_fingerprints(["f4"])
    kb.rows["f4"]["content"] = "edited since"

    assert (await kb.delete_selected_facts(listed))["left_ids"] == ["f4"] and "f4" in kb.rows


@pytest.mark.asyncio
async def test_a_fact_that_changed_stays_in_every_collection(kb):
    listed = await kb.fact_fingerprints(["f1", "f2"])
    kb.write("f2", "edited since")

    result = await kb.delete_selected_facts(listed)

    assert (result["deleted_ids"], result["left_ids"], result["failed_ids"]) == (["f1"], ["f2"], [])
    assert kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}} and kb.sets["fact:collections:f2"] == {"c1", "c2"}


@pytest.mark.asyncio
async def test_a_fact_whose_delete_fails_stays_in_every_collection(kb):
    kb.failing.add("f2")

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert (result["deleted_ids"], result["failed_ids"]) == (["f1"], ["f2"])
    assert "f2" in kb.facts and kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}


@pytest.mark.asyncio
async def test_a_fact_someone_else_deleted_is_left_and_taken_out_of_its_collections(kb):
    listed = await kb.fact_fingerprints(["f3"])
    del kb.rows["f3"], kb.hashes["fact:f3"]

    assert (await kb.delete_selected_facts(listed))["left_ids"] == ["f3"]
    assert kb.collections["c1"] == {"f2"}


@pytest.mark.asyncio
async def test_each_deleted_fact_bumps_the_retrieval_epoch_through_the_wrapped_delete(kb):
    await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert [call.args for call in kb.bump.await_args_list] == [(CHECKED_DELETE.reason,)] * 2
    assert kb.bm25_refreshes == 1


@pytest.mark.asyncio
async def test_a_collection_that_cannot_be_settled_is_reported_with_the_deletes(kb, monkeypatch):
    monkeypatch.setattr(kb, "_update_collection_fact_count", AsyncMock(side_effect=ConnectionError("redis went away")))

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert sorted(result["deleted_ids"]) == ["f1", "f2"] and result["not_unlinked_ids"] == ["f2"]


@pytest.mark.asyncio
async def test_a_bulk_delete_that_breaks_reports_every_fact_as_failed(kb, monkeypatch):
    monkeypatch.setattr(kb, "bulk_delete", AsyncMock(return_value={"status": "error", "message": "down"}))

    result = await kb.delete_selected_facts(await kb.fact_fingerprints(["f1", "f2"]))

    assert (result["deleted_ids"], result["failed_ids"]) == ([], ["f1", "f2"])
    assert kb.collections == {"c1": {"f2", "f3"}, "c2": {"f2"}}
