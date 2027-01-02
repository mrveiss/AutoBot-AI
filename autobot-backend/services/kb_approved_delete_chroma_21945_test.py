# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An approved delete that leaves a vector behind is a failure, not a success (#21945).

The approval, proposal and audit fakes are the ones of ``kb_collection_delete_action_21383_test``; here the
per-fact delete and the Chroma lease wrapper are the real ones. No real Redis or Chroma is touched.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.coordination.collection_lease import CollectionLeaseUnavailable
from knowledge.fact_delete import FactDeleteMixin, delete_fact_vector
from services import kb_collection_delete_action as action
from services import kb_collection_delete_action_21383_test as base
from utils.leased_chroma import LeasedChromaCollection

world = base.world


def _selected(ids):
    return action.DOCUMENTS_DELETE, base._selected(ids)


class _Raw:
    """A Chroma collection whose delete works, or fails with *error*."""

    name = "kb_facts"

    def __init__(self, error=None, read_error=None, older=(), fail_from=0):
        self.error, self.deleted = error, []
        self.read_error, self.older, self.fail_from = read_error, list(older), fail_from

    def get(self, **_kwargs):
        if self.read_error:
            raise self.read_error
        return {"ids": self.older, "metadatas": [{} for _ in self.older]}

    def delete(self, **kwargs):
        if self.error and len(self.deleted) >= self.fail_from:
            raise self.error
        self.deleted.append(kwargs)


def _real_delete_path(world, monkeypatch, raw):
    """``delete_selected_facts`` runs the real per-fact delete over a leased collection; only the stores are fake."""
    kb = world.kb
    store = MagicMock(_collection=LeasedChromaCollection(raw))
    host = _DeleteHost(store)

    async def delete_selected(fact_ids, confirm=False, approved=None):
        if not confirm:
            return {"success": True, "facts_to_delete": len(fact_ids)}
        for fid in fact_ids:
            result = await host.delete_fact(fid)
            if result["status"] != "success":
                return {"success": False, "message": result["message"]}
        return {"success": True, "deleted_count": len(fact_ids)}

    monkeypatch.setattr(kb, "delete_selected_facts", delete_selected)
    return host


class _DeleteHost(FactDeleteMixin):
    """The real ``FactDeleteMixin.delete_fact``; the durable row and the counters are in memory."""

    def __init__(self, vector_store):
        self.vector_store, self.rows = vector_store, {"f1"}

    def ensure_initialized(self):
        return None

    def redis(self):
        return AsyncMock()  # handed on after the row delete (#21984); unused, since these facts have no category

    async def _read_fact_for_write(self, fact_id):
        return ({"content": "c"}, {}) if fact_id in self.rows else None

    async def _durable_delete(self, fact_id):
        self.rows.discard(fact_id)
        return True, None

    async def _cleanup_fact_mappings(self, fact_id, content, metadata):
        return None

    async def _increment_stat(self, field, amount=1):
        return None

    async def _decrement_stat(self, field, amount=1):
        return None

    def _schedule_bm25_refresh(self):
        return None


@pytest.mark.asyncio
async def test_a_chroma_delete_failure_in_an_approved_delete_is_audited_as_failed(
    world, monkeypatch, chroma_delete_leases
):
    host = _real_delete_path(world, monkeypatch, _Raw(error=ConnectionError("chroma is down")))

    with pytest.raises(RuntimeError, match="refused the deletion"):
        await base._run(*_selected(["f1"]))

    last = world.audit.await_args.kwargs
    assert last["result"] == "failed" and last["details"]["phase"] == "failure"
    assert host.rows == {"f1"}, "the durable row went although its vector is still searchable"
    assert chroma_delete_leases == ["kb_facts"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        {"read_error": ConnectionError("chroma is down")},
        {"older": ["uuid-1"], "error": ConnectionError("chroma is down"), "fail_from": 1},
    ],
    ids=["the read of older rows", "the delete of older rows"],
)
async def test_an_approved_delete_that_stops_after_the_first_row_keeps_the_fact(
    world, monkeypatch, chroma_delete_leases, raw
):
    store = _Raw(**raw)
    host = _real_delete_path(world, monkeypatch, store)

    with pytest.raises(RuntimeError, match="refused the deletion"):
        await base._run(*_selected(["f1"]))

    assert store.deleted == [{"ids": ["f1"]}]
    assert world.audit.await_args.kwargs["result"] == "failed" and host.rows == {"f1"}


@pytest.mark.asyncio
async def test_an_approved_delete_removes_the_vector_by_id_under_its_delete_lease(world, monkeypatch):
    raw = _Raw()
    host = _real_delete_path(world, monkeypatch, raw)

    await base._run(*_selected(["f1"]))

    assert raw.deleted == [{"ids": ["f1"]}] and host.rows == set()


@pytest.mark.asyncio
async def test_a_refused_delete_lease_deletes_nothing_and_is_audited_as_failed(world, monkeypatch):
    raw = _Raw()
    host = _real_delete_path(world, monkeypatch, raw)

    def _refused(name):
        raise CollectionLeaseUnavailable(name, "held by a writer")

    monkeypatch.setattr("utils.leased_chroma.delete_lease", _refused)

    with pytest.raises(CollectionLeaseUnavailable):
        await base._run(*_selected(["f1"]))

    assert raw.deleted == [] and host.rows == {"f1"}
    assert world.audit.await_args.kwargs["result"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("no_id", [None, "", "None"])
async def test_a_missing_fact_id_never_reaches_the_store(no_id):
    raw = _Raw()
    store = MagicMock(_collection=raw)

    with pytest.raises(ValueError, match="nothing deleted"):
        await delete_fact_vector(store, no_id)
    assert raw.deleted == [] and not store.delete.called

    await delete_fact_vector(store, "f1")
    assert raw.deleted == [{"ids": ["f1"]}]
    assert not store.delete.called  # by ids only: delete(ref_doc_id) also takes other chunks' rows (#24644)
