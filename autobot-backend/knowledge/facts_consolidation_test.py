# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for A3 (#12554) — memory.consolidate_facts decay/prune.

Asserts the no-data-loss invariant (owned/verified/pinned/recalled/new/high-quality
facts are never pruned), that dry-run deletes nothing, and that enforcing mode
deletes only facts meeting ALL prune conditions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

import knowledge.facts as facts_mod
from autobot_shared.ssot_config import config
from knowledge.facts import FactsMixin, _fact_is_protected
from knowledge.serving import STORE_REDIS, mark_superseded

NOW = datetime(2026, 7, 26, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=200)).isoformat()
RECENT = (NOW - timedelta(days=5)).isoformat()
# Instrumentation epoch: 1 year ago, so OLD (200d) is post-epoch and eligible.
EPOCH = (NOW - timedelta(days=365)).isoformat()
EPOCH_DT = NOW - timedelta(days=365)
PRE_EPOCH = (NOW - timedelta(days=400)).isoformat()  # predates instrumentation


def _fact(fid, *, quality=0.0, access=0, ts=OLD, **meta):
    m = {"quality_score": quality, "access_count": access, "timestamp": ts}
    m.update(meta)
    return {"fact_id": fid, "content": f"c-{fid}", "metadata": m, "timestamp": ts}


class _KB(FactsMixin):
    def __init__(self, facts):
        self._facts = facts
        self.ensure_initialized = MagicMock()
        self.get_all_facts = AsyncMock(return_value=facts)
        self.get_fact = MagicMock(side_effect=lambda fid: next((f for f in facts if f["fact_id"] == fid), None))
        self.delete_fact_if_unchanged = AsyncMock(return_value={"status": "success"})
        self._schedule_bm25_refresh = MagicMock()


@pytest.fixture(autouse=True)
def _no_rows(monkeypatch):
    """These facts live in the hash only: the durable store has no row of them."""
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=None))


# ---- protection predicate --------------------------------------------------


@pytest.mark.parametrize(
    "meta",
    [
        {"important": True},
        {"preserve": True},
        {"pinned": True},
        {"owner_id": "u1"},
        {"user_id": "u1"},
        {"verification_status": "verified"},
        {"unique_key": "man_page:ls"},  # curated (man-page) -> protected
        {"source_connector_id": "confluence-1"},  # ingested -> protected
    ],
)
def test_protected_facts_recognised(meta):
    assert _fact_is_protected(meta) is True


def test_unprotected_fact():
    assert _fact_is_protected({"quality_score": 0.0}) is False


# ---- candidate collection --------------------------------------------------


def test_only_dead_facts_are_candidates():
    kb = _KB([])
    cutoff = NOW - timedelta(days=180)
    facts = [
        _fact("dead", quality=0.0, access=0, ts=OLD),  # prunable
        _fact("recalled", quality=0.0, access=3, ts=OLD),  # accessed -> keep
        _fact("quality", quality=0.9, access=0, ts=OLD),  # high quality -> keep
        _fact("new", quality=0.0, access=0, ts=RECENT),  # too new -> keep
        _fact("owned", quality=0.0, access=0, ts=OLD, owner_id="u1"),  # owned -> keep
        _fact("noage", quality=0.0, access=0, ts=""),  # unknown age -> keep
        _fact("preepoch", quality=0.0, access=0, ts=PRE_EPOCH),  # predates A1 -> keep
        _fact("curated", quality=0.0, access=0, ts=OLD, unique_key="man_page:ls"),  # curated -> keep
    ]
    ids = kb._collect_prune_candidates(facts, quality_floor=0.1, cutoff=cutoff, epoch=EPOCH_DT)
    assert ids == ["dead"]


def test_pre_epoch_facts_never_pruned():
    # A fact predating instrumentation has an unknown recall history: access_count
    # == 0 is meaningless, so it must be kept regardless of age/quality.
    kb = _KB([])
    cutoff = NOW - timedelta(days=180)
    facts = [_fact("ancient", quality=0.0, access=0, ts=PRE_EPOCH)]
    assert kb._collect_prune_candidates(facts, quality_floor=0.1, cutoff=cutoff, epoch=EPOCH_DT) == []


# ---- consolidate_facts orchestration ---------------------------------------


@pytest.mark.asyncio
async def test_epoch_unset_disables_pruning(monkeypatch):
    # An unconfigured deploy (no epoch) can never delete — feature is inert.
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", "")
    kb = _KB([_fact("dead", quality=0.0, access=0, ts=OLD)])
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    assert summary["epoch_unset"] is True
    assert summary["candidates"] == 0
    kb.get_all_facts.assert_not_awaited()
    kb.delete_fact_if_unchanged.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_deletes_nothing(monkeypatch):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    facts = [_fact("dead", quality=0.0, access=0, ts=OLD)]
    kb = _KB(facts)
    summary = await kb.consolidate_facts(dry_run=True, now=NOW)
    kb.delete_fact_if_unchanged.assert_not_awaited()
    assert summary["candidates"] == 1
    assert summary["pruned"] == 0
    assert summary["dry_run"] is True


@pytest.mark.asyncio
async def test_enforce_deletes_only_dead_facts(monkeypatch):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    facts = [
        _fact("dead", quality=0.0, access=0, ts=OLD),
        _fact("owned", quality=0.0, access=0, ts=OLD, owner_id="u1"),
        _fact("recalled", quality=0.0, access=9, ts=OLD),
        _fact("ancient", quality=0.0, access=0, ts=PRE_EPOCH),
    ]
    kb = _KB(facts)
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    kb.delete_fact_if_unchanged.assert_awaited_once_with("dead", None, _skip_bm25_refresh=True)
    assert summary["pruned"] == 1
    assert summary["remaining"] == 3
    kb._schedule_bm25_refresh.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"pinned": True},
        {"access_count": 1},
        {"owner_id": "u1"},
        {"collection": config.research_quarantine_collection},
        mark_superseded(STORE_REDIS),
    ],
)
async def test_a_fact_that_changes_after_the_scan_is_kept(monkeypatch, change):
    """#24188: the second fact is pinned, used, taken over or held back while the first one is being deleted."""
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    facts = [_fact("first"), _fact("second")]
    kb = _KB(facts)

    async def _delete(fid, _checked, **_kwargs):
        facts[1]["metadata"].update(change)
        return {"status": "success"}

    kb.delete_fact_if_unchanged.side_effect = _delete
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    kb.delete_fact_if_unchanged.assert_awaited_once_with("first", None, _skip_bm25_refresh=True)
    assert (summary["candidates"], summary["pruned"], summary["kept_changed"]) == (2, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [{"return_value": None}, {"side_effect": RuntimeError("redis down")}])
async def test_a_fact_that_cannot_be_checked_again_is_not_deleted(monkeypatch, read):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    kb = _KB([_fact("dead")])
    kb.get_fact = MagicMock(**read)
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    kb.delete_fact_if_unchanged.assert_not_awaited()
    assert (summary["pruned"], summary["kept_changed"]) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row_text, status, counts",
    [("c-dead", "success", (1, 0)), ("c-dead", "changed", (0, 1)), ("newer", "success", (0, 1))],
    ids=["as-checked", "replaced-at-the-delete", "row-newer-than-the-hash"],
)
async def test_the_clean_up_deletes_only_the_row_it_checked(monkeypatch, row_text, status, counts):
    """#24249: the delete names the row that was read before the fact was judged."""
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    row = {"content": row_text, "metadata": {}, "content_hash": "h"}
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=row))
    kb = _KB([_fact("dead")])
    kb.delete_fact_if_unchanged.return_value = {"status": status}
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    assert (summary["pruned"], summary["kept_changed"]) == counts
    if row_text == "c-dead":
        kb.delete_fact_if_unchanged.assert_awaited_once_with("dead", row, _skip_bm25_refresh=True)
    else:
        kb.delete_fact_if_unchanged.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "in_the_row",
    [
        {"collection": config.research_quarantine_collection},
        mark_superseded(STORE_REDIS),
        {"pinned": True},
        {"quality_score": 1.0},
        {"timestamp": RECENT},
    ],
    ids=["quarantined", "superseded", "pinned", "better", "stored-just-now"],
)
async def test_a_row_replaced_with_the_same_text_is_judged_before_its_hash_follows(monkeypatch, in_the_row):
    """#24249: a write stores its row first, so the old hash says nothing about the row that would be deleted."""
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    fact = _fact("dead")
    row = {"content": fact["content"], "metadata": {**fact["metadata"], **in_the_row}, "content_hash": "h"}
    monkeypatch.setattr("knowledge.fact_store.load_fact", AsyncMock(return_value=row))
    kb = _KB([fact])
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    kb.delete_fact_if_unchanged.assert_not_awaited()
    assert (summary["candidates"], summary["pruned"], summary["kept_changed"]) == (1, 0, 1)


@pytest.mark.asyncio
async def test_circuit_breaker_refuses_mass_prune(monkeypatch):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_MAX_PER_RUN", 2)
    facts = [_fact(f"dead{i}", quality=0.0, access=0, ts=OLD) for i in range(5)]
    kb = _KB(facts)
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    assert summary["circuit_broken"] is True
    assert summary["pruned"] == 0
    kb.delete_fact_if_unchanged.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_failure_returns_empty_summary(monkeypatch):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", EPOCH)
    kb = _KB([])
    kb.get_all_facts = AsyncMock(side_effect=RuntimeError("redis down"))
    summary = await kb.consolidate_facts(dry_run=False, now=NOW)
    assert summary == {
        "scanned": 0,
        "candidates": 0,
        "pruned": 0,
        "remaining": 0,
        "dry_run": False,
        "scan_failed": True,
    }
    kb.delete_fact_if_unchanged.assert_not_awaited()


@pytest.mark.parametrize("scan_failed", [True, False])
def test_only_a_run_that_read_the_facts_counts_as_the_last_run(monkeypatch, scan_failed):
    from workers import consolidate_tasks as tasks

    async def _run():
        return {"scanned": 0, **({"scan_failed": True} if scan_failed else {})}

    client = MagicMock()
    monkeypatch.setattr(tasks, "_run_facts_consolidation", _run)
    monkeypatch.setattr(tasks, "_get_redis", lambda: client)
    result = tasks.consolidate_facts.run()
    assert result["status"] == ("failed" if scan_failed else "success")
    assert client.set.called is not scan_failed


def test_a_fact_whose_metadata_cannot_be_read_is_kept():
    """Its owner, its pin and its quality are unknown then, not absent."""
    stored = {b"content": b"c", b"timestamp": OLD.encode()}
    kb = _KB([])
    cutoff = NOW - timedelta(days=180)
    readable = kb._process_fact_data("fact:readable", {**stored, b"metadata": b'{"quality_score": 0.0}'})
    broken = kb._process_fact_data("fact:broken", {**stored, b"metadata": b'{"pinned": tr'})
    assert kb._collect_prune_candidates([readable, broken], 0.1, cutoff, EPOCH_DT) == ["readable"]


def test_unparseable_usage_metadata_keeps_the_fact():
    """The fail-safe branch review found untested.

    A fact whose usage metadata cannot be parsed must be KEPT. Treating garbage
    as "never accessed, no quality" would make the least-understood facts the
    first to be deleted.

    For ``access_count`` only TRUTHY garbage reaches that branch: the predicate reads
    ``int(meta.get("access_count", 0) or 0)``, so a falsy-but-wrong value —
    ``[]``, ``""``, ``None`` — is normalised to 0 by the ``or`` and never raises.
    That distinction is the subject of a separate finding; here the branch that
    does exist is pinned.
    """
    kb = _KB([])
    cutoff = EPOCH_DT + timedelta(days=400)
    facts = [
        {
            "fact_id": "unparseable-quality",
            "timestamp": (EPOCH_DT + timedelta(days=1)).isoformat(),
            "metadata": {"quality_score": "not-a-number", "access_count": 0},
        },
        {
            "fact_id": "unparseable-access",
            "timestamp": (EPOCH_DT + timedelta(days=1)).isoformat(),
            "metadata": {"quality_score": 0.01, "access_count": "many"},
        },
    ]
    assert kb._collect_prune_candidates(facts, quality_floor=0.1, cutoff=cutoff, epoch=EPOCH_DT) == []
