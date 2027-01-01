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


async def _run_selected(world, ids):
    """Ask for the delete of these facts and run it as approved."""
    await base._run(action.DOCUMENTS_DELETE, await base._selected(world, ids))


class _Raw:
    """A Chroma collection whose delete works, or fails with *error*."""

    name = "kb_facts"

    def __init__(self, error=None):
        self.error, self.deleted = error, []

    def delete(self, **kwargs):
        if self.error:
            raise self.error
        self.deleted.append(kwargs)


def _real_delete_path(world, monkeypatch, raw):
    """Each fact the approved delete reaches goes through the real per-fact delete over a leased collection."""
    host = _DeleteHost(MagicMock(_collection=LeasedChromaCollection(raw)))

    async def delete_checked(fact_id, checked, *, _skip_bm25_refresh=False):
        result = await host.delete_fact(fact_id, _skip_bm25_refresh=_skip_bm25_refresh)
        if result["status"] == "success":
            world.kb.forget(fact_id)
        return result

    monkeypatch.setattr(world.kb, "delete_fact_if_unchanged", delete_checked)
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

    with pytest.raises(RuntimeError, match="only 0 of 1"):
        await _run_selected(world, ["f1"])

    last = world.audit.await_args.kwargs
    assert last["result"] == "failed" and last["details"]["phase"] == "failure"
    assert host.rows == {"f1"}, "the durable row went although its vector is still searchable"
    assert chroma_delete_leases == ["kb_facts"]


@pytest.mark.asyncio
async def test_an_approved_delete_removes_the_vector_by_id_under_its_delete_lease(world, monkeypatch):
    raw = _Raw()
    host = _real_delete_path(world, monkeypatch, raw)

    await _run_selected(world, ["f1"])

    assert raw.deleted == [{"ids": ["f1"]}] and host.rows == set()


@pytest.mark.asyncio
async def test_a_refused_delete_lease_deletes_nothing_and_is_audited_as_failed(world, monkeypatch):
    raw = _Raw()
    host = _real_delete_path(world, monkeypatch, raw)

    def _refused(name):
        raise CollectionLeaseUnavailable(name, "held by a writer")

    monkeypatch.setattr("utils.leased_chroma.delete_lease", _refused)

    with pytest.raises(CollectionLeaseUnavailable):
        await _run_selected(world, ["f1"])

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
    store.delete.assert_called_once_with("f1")
