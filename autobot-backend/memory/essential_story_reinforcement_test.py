# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for A2 (#12553) — usage-aware effective-score reinforcement ranking.

Covers the effective-score formula, the recency factor, the now-order-sensitive
rendered-story order, and the end-to-end ranking in ``_fetch_top_facts`` — including the
invariant that reinforcement disabled / weight 0 reproduces the pre-A2 pure
``quality_score`` ordering.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import memory.essential_story as es
from autobot_shared.env_utils import env_float
from autobot_shared.logging_once import reset_log_once
from autobot_shared.scoping import Principal
from autobot_shared.ssot_config import config
from knowledge.acl_epoch import principal_scope_key
from knowledge.fact_stream import _eligible
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import SYSTEM_SCOPE, _authenticated_principal, kb_principal
from memory.essential_story import (
    EssentialStoryGenerator,
    _effective_score,
    _recency_factor,
)

NOW = datetime(2026, 7, 26, tzinfo=timezone.utc)

ALICE = kb_principal({"user_id": "alice"})


def _fact(fid, quality, access=0, last_accessed=None, category="general", content=None):
    return {
        "fact_id": fid,
        "content": content or f"content-{fid}",
        "metadata": {
            "quality_score": quality,
            "access_count": access,
            "last_accessed": last_accessed or "",
            "category": category,
            "owner_id": "alice",
            "visibility": "private",
        },
    }


# ---- effective score -------------------------------------------------------


def test_effective_score_weight_zero_returns_raw_quality(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.0)
    f = _fact("a", 0.5, access=999, last_accessed=NOW.isoformat())
    assert _effective_score(f, NOW) == 0.5


def test_effective_score_disabled_returns_raw_quality(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", False)
    f = _fact("a", 0.5, access=999, last_accessed=NOW.isoformat())
    assert _effective_score(f, NOW) == 0.5


def test_effective_score_boosts_by_access(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    hot = _fact("hot", 0.5, access=50)
    cold = _fact("cold", 0.5, access=0)
    assert _effective_score(hot, NOW, max_access=50) > _effective_score(cold, NOW, max_access=50)


def test_effective_score_normalized_boost_does_not_swamp_quality(monkeypatch):
    # A high-quality never-accessed fact must still beat a low-quality
    # heavily-accessed one: the usage boost is normalised + bounded by weight.
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    pristine = _fact("pristine", 1.0, access=0)
    popular = _fact("popular", 0.2, access=1_000_000, last_accessed=NOW.isoformat())
    assert _effective_score(pristine, NOW, max_access=1_000_000) > _effective_score(popular, NOW, max_access=1_000_000)


def test_effective_score_no_boost_without_max_access(monkeypatch):
    # Degenerate set (nobody accessed): usage term is 0, ordering is by quality.
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    f = _fact("a", 0.5, access=0)
    assert _effective_score(f, NOW, max_access=0) == 0.5


def test_effective_score_tolerates_garbage(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    f = {"metadata": {"quality_score": "nan-ish", "access_count": "lots"}}
    # Falls back to 0 quality + 0 access without raising.
    assert _effective_score(f, NOW) == 0.0


# ---- recency factor --------------------------------------------------------


def test_recency_factor_now_is_one():
    assert _recency_factor(NOW.isoformat(), NOW) == 1.0


def test_recency_factor_missing_is_zero():
    assert _recency_factor("", NOW) == 0.0
    assert _recency_factor(None, NOW) == 0.0


def test_recency_factor_unparseable_is_zero():
    assert _recency_factor("not-a-date", NOW) == 0.0


def test_recency_factor_decays_with_age(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_RECENCY_HALFLIFE_SECONDS", 30 * 24 * 3600)
    old = (NOW - timedelta(days=30)).isoformat()
    assert _recency_factor(old, NOW) == pytest.approx(0.5, abs=0.01)


# ---- rendered-story order sensitivity (was the fingerprint layer, folded into the one epoch-keyed cache) ----


@pytest.mark.asyncio
async def test_rendered_story_is_order_sensitive():
    a, b = _fact("a", 0.9), _fact("b", 0.8)
    gen = EssentialStoryGenerator()
    assert await gen._format_output([a, b]) != await gen._format_output([b, a])


@pytest.mark.asyncio
async def test_rendered_story_stable_for_same_order():
    a, b = _fact("a", 0.9), _fact("b", 0.8)
    gen = EssentialStoryGenerator()
    assert await gen._format_output([a, b]) == await gen._format_output([a, b])


# ---- end-to-end ranking in _fetch_top_facts --------------------------------


@pytest.fixture(autouse=True)
def _serve_pages():
    """Serve ``kb.facts`` through the real quarantine predicate in pages of 50 (cursor 0 = done), as ``get_facts_page``."""

    async def _page(kb, cursor=0, count=100, collection=None):
        rows = kb.facts[cursor : cursor + 50]
        end = cursor + 50
        return (end if end < len(kb.facts) else 0), list(
            _eligible(list(range(len(rows))), rows, lambda k, r, c: r, None, False)
        )

    with patch.object(es, "get_facts_page", _page):
        yield


def _patch_kb(facts):
    kb = MagicMock()
    kb.facts = facts
    kb.record_fact_access = AsyncMock()
    kb.ownership_manager = KnowledgeOwnership(None)  # #16665: the real visibility decision
    return kb


@pytest.mark.asyncio
async def test_fetch_top_facts_reinforced_order(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    # Equal quality; the high-access fact must be selected/ranked first.
    facts = [_fact("cold", 0.5, access=0), _fact("hot", 0.5, access=100)]
    kb = _patch_kb(facts)
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=kb)):
        gen = EssentialStoryGenerator()
        selected = await gen._fetch_top_facts(max_tokens=1000, principal=ALICE)
    assert [f["fact_id"] for f in selected][0] == "hot"
    kb.record_fact_access.assert_awaited_once()


@pytest.mark.asyncio
async def test_fetch_top_facts_weight_zero_matches_quality_order(monkeypatch):
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.0)
    # Reinforcement off: order is pure quality desc regardless of access.
    facts = [
        _fact("low", 0.1, access=1000),
        _fact("high", 0.9, access=0),
        _fact("mid", 0.5, access=500),
    ]
    kb = _patch_kb(facts)
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=kb)):
        gen = EssentialStoryGenerator()
        selected = await gen._fetch_top_facts(max_tokens=1000, principal=ALICE)
    assert [f["fact_id"] for f in selected] == ["high", "mid", "low"]


@pytest.mark.asyncio
async def test_fetch_top_facts_ties_are_deterministic(monkeypatch):
    # Equal quality + equal access: order must be stable (by fact_id), not
    # dependent on the (non-deterministic) get_facts_page page-walk order — otherwise
    # the rendered (order-sensitive) story would flip between rebuilds.
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    order_a = [_fact("b", 0.5, access=1), _fact("a", 0.5, access=1), _fact("c", 0.5, access=1)]
    order_b = list(reversed(order_a))
    out = []
    for facts in (order_a, order_b):
        kb = _patch_kb(facts)
        with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=kb)):
            selected = await EssentialStoryGenerator()._fetch_top_facts(max_tokens=1000, principal=ALICE)
        out.append([f["fact_id"] for f in selected])
    assert out[0] == out[1] == ["a", "b", "c"]


def test_env_float_falls_back_on_garbage(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TEST_FLOAT", "not-a-float")
    assert env_float("AUTOBOT_TEST_FLOAT", 0.3, reject_nan=True) == 0.3
    monkeypatch.setenv("AUTOBOT_TEST_FLOAT", "nan")
    assert env_float("AUTOBOT_TEST_FLOAT", 0.3, reject_nan=True) == 0.3
    monkeypatch.setenv("AUTOBOT_TEST_FLOAT", "0.7")
    assert env_float("AUTOBOT_TEST_FLOAT", 0.3, reject_nan=True) == 0.7


# ---- #16665: the story is built only from facts its principal may read ----------


@pytest.mark.asyncio
async def test_essential_story_never_contains_another_users_private_fact():
    facts = [_fact("mine", 0.9, content="alice secret"), _fact("sys", 0.5, content="for everyone")]
    facts[1]["metadata"].update(owner_id="admin", visibility="system")
    bob = kb_principal({"user_id": "bob"})
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))):
        for_bob = await EssentialStoryGenerator()._fetch_top_facts(max_tokens=1000, principal=bob)
        for_alice = await EssentialStoryGenerator()._fetch_top_facts(max_tokens=1000, principal=ALICE)

    assert [f["fact_id"] for f in for_bob] == ["sys"]
    assert [f["fact_id"] for f in for_alice] == ["mine", "sys"]


@pytest.mark.asyncio
async def test_essential_story_without_a_principal_is_empty_not_unscoped():
    facts = [_fact("mine", 0.9, content="alice secret")]
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))):
        story = await EssentialStoryGenerator().generate("default")

    assert story == ""


# ---- #18073: principal-scoped scan, whole-set ranking, principal-keyed cache -----------------


def _shared(fid, quality, **meta):
    fact = _fact(fid, quality, content=f"shared-{fid}")
    fact["metadata"].update(owner_id="admin", visibility="system", **meta)
    return fact


@pytest.mark.asyncio
async def test_private_and_quarantined_facts_never_reach_another_users_block():
    """#18073: A's PRIVATE fact and a quarantined fact are absent from B's and a plain admin's block."""
    quarantined = _shared("held", 0.99, collection=config.research_quarantine_collection)
    facts = [_fact("a-private", 0.95), quarantined, _shared("ok", 0.5)]
    bob = kb_principal({"user_id": "bob"})
    admin = kb_principal({"user_id": "root", "role": "admin"})
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))):
        for who in (bob, admin, ALICE):
            ids = [f["fact_id"] for f in await EssentialStoryGenerator()._fetch_top_facts(1000, principal=who)]
            assert "held" not in ids
            assert ("a-private" in ids) == (who is ALICE)
            assert "ok" in ids


@pytest.mark.asyncio
async def test_top_eligible_fact_is_selected_with_more_than_200_facts():
    """#18073: 450 facts over 9 pages; the best eligible fact sits on the last page, a better PRIVATE one on the first."""
    facts = [_fact("a-private", 5.0)]
    facts += [_shared(f"s{i:03d}", 0.1 + i / 1000) for i in range(449)]
    facts[-1] = _shared("best", 2.0)
    bob = kb_principal({"user_id": "bob"})
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))):
        selected = await EssentialStoryGenerator()._fetch_top_facts(1000, principal=bob)
    assert selected[0]["fact_id"] == "best"
    assert all(f["fact_id"] != "a-private" for f in selected)


def test_the_story_scope_separates_users_groups_authentication_and_the_superadmin():
    bob = kb_principal({"user_id": "bob"})
    anon = Principal("alice", None, frozenset(), is_authenticated=False)
    root = _authenticated_principal("alice", None, [], True)
    scopes = {principal_scope_key(p, "e1") for p in (ALICE, bob, SYSTEM_SCOPE, anon, root)}
    assert len(scopes) == 5
    assert principal_scope_key(ALICE, "e1") != principal_scope_key(ALICE, "e2")
    assert "{scope}" in es._STORY_CACHE_KEY


@pytest.fixture
def story_cache():
    """The ONE cache layer, patched: get misses, set is recorded; the epoch is trusted and settable."""
    state = {"epoch": "e1"}
    get = AsyncMock(return_value=None)
    put = AsyncMock()

    async def _epoch():
        return state["epoch"]

    with (
        patch.object(es, "_trusted_epoch", _epoch),
        patch.object(EssentialStoryGenerator, "_get_story", get),
        patch.object(EssentialStoryGenerator, "_set_story", put),
    ):
        yield state, get, put


@pytest.mark.asyncio
async def test_generate_keys_the_cache_by_principal(story_cache):
    _, get, put = story_cache
    bob = kb_principal({"user_id": "bob"})
    gen = EssentialStoryGenerator()
    with patch.object(gen, "_fetch_top_facts", AsyncMock(return_value=[_fact("x", 0.5)])):
        await gen.generate("default", principal=ALICE)
        await gen.generate("default", principal=bob)
    keys = [c.args[0] for c in get.await_args_list]
    assert keys[0] == es._STORY_CACHE_KEY.format(model_name="default", scope=principal_scope_key(ALICE, "e1"))
    assert principal_scope_key(bob, "e1") in keys[1] and keys[0] != keys[1]
    assert [c.args[0] for c in put.await_args_list] == keys


@pytest.mark.asyncio
async def test_bumping_the_acl_epoch_makes_the_next_generate_miss(story_cache):
    state, get, put = story_cache
    stored = {}
    get.side_effect = lambda key: stored.get(key)
    put.side_effect = lambda key, story: stored.__setitem__(key, story)
    gen = EssentialStoryGenerator()
    fetch = AsyncMock(return_value=[_fact("x", 0.5)])
    with patch.object(gen, "_fetch_top_facts", fetch):
        await gen.generate("default", principal=ALICE)
        await gen.generate("default", principal=ALICE)
        assert fetch.await_count == 1  # same epoch: served from the cache
        state["epoch"] = "e2"  # a fact was made private / deleted / quarantined
        await gen.generate("default", principal=ALICE)
    assert fetch.await_count == 2


@pytest.mark.asyncio
async def test_an_untrusted_epoch_bypasses_the_cache_read_and_write(story_cache):
    state, get, put = story_cache
    state["epoch"] = None
    gen = EssentialStoryGenerator()
    with patch.object(gen, "_fetch_top_facts", AsyncMock(return_value=[_fact("x", 0.5)])):
        story = await gen.generate("default", principal=ALICE)
    assert "content-x" in story
    get.assert_not_awaited()
    put.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_misses_for_one_principal_rebuild_once(story_cache):
    gen = EssentialStoryGenerator()
    gate = asyncio.Event()

    async def _slow(*_a, **_k):
        await gate.wait()
        return [_fact("x", 0.5)]

    fetch = AsyncMock(side_effect=_slow)
    with patch.object(gen, "_fetch_top_facts", fetch):
        calls = [asyncio.ensure_future(gen.generate("default", principal=ALICE)) for _ in range(3)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*calls)
    assert fetch.await_count == 1 and len(set(results)) == 1 and not es._REBUILDS._tasks


@pytest.mark.asyncio
async def test_a_kb_without_an_ownership_manager_yields_an_empty_story_without_a_scan(monkeypatch):
    reset_log_once(es.logger)
    kb = MagicMock()
    kb.ownership_manager = None
    scan = AsyncMock(side_effect=AssertionError("no scan without a visibility decision"))
    with (
        patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(es, "get_facts_page", scan),
    ):
        with patch.object(es.logger, "log") as emitted:
            assert await EssentialStoryGenerator()._fetch_top_facts(max_tokens=1000, principal=ALICE) == []
            assert await EssentialStoryGenerator()._fetch_top_facts(max_tokens=1000, principal=ALICE) == []
    assert emitted.call_count == 1  # logged once per process, not once per turn


@pytest.mark.asyncio
async def test_read_bodies_stops_scanning_once_every_wanted_id_is_found():
    pages = [[_fact("a", 0.5)], [_fact("b", 0.4)], [_fact("c", 0.3)]]
    served = []

    async def _page(_kb, cursor=0, count=100, collection=None):
        served.append(cursor)
        return (cursor + 1 if cursor + 1 < len(pages) else 0), pages[cursor]

    kb = _patch_kb([])
    with patch.object(es, "get_facts_page", _page):
        bodies = await es._read_bodies(kb, ALICE, ["a"])
    assert [b["fact_id"] for b in bodies] == ["a"] and served == [0]


@pytest.mark.asyncio
async def test_high_access_lower_quality_fact_survives_many_higher_quality_low_access_facts(monkeypatch):
    """#18073 AC5: X (q=0.50, access=1000=M, true 0.80) beats 250 Y (q=0.52, access=1) the loose pool bound evicted."""
    monkeypatch.setattr(es, "_REINFORCE_WEIGHT", 0.3)
    monkeypatch.setattr(es, "_REINFORCE_ENABLED", True)
    facts = [_shared(f"y{i:03d}", 0.52) for i in range(250)] + [_shared("x", 0.50)]
    for f in facts:
        f["metadata"]["access_count"] = 1000 if f["fact_id"] == "x" else 1
    bob = kb_principal({"user_id": "bob"})
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))):
        selected = await EssentialStoryGenerator()._fetch_top_facts(100000, principal=bob)
    assert selected[0]["fact_id"] == "x"


@pytest.mark.asyncio
async def test_id_less_facts_do_not_collapse_into_one_entry_or_crash():
    nameless = [_shared("", 0.4), _shared("", 0.4), _shared("kept", 0.5)]
    bob = kb_principal({"user_id": "bob"})
    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(nameless))):
        selected = await EssentialStoryGenerator()._fetch_top_facts(1000, principal=bob)
    assert [f["fact_id"] for f in selected] == ["kept"]


@pytest.mark.asyncio
async def test_superadmin_root_read_is_audited_once_per_generation_not_per_page():
    """#19860: 120 facts span 3 pages; the private ones are bypassed extras, audited in ONE entry."""
    facts = [_fact(f"p{i:03d}", 0.5) for i in range(120)]
    root = _authenticated_principal("root", None, [], True)
    audit = AsyncMock(return_value=True)
    with (
        patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))),
        patch("knowledge.root_read.audit_admin_read", audit),
    ):
        selected = await EssentialStoryGenerator()._fetch_top_facts(100000, principal=root)
    assert len(selected) == 120
    assert audit.await_count == 1


@pytest.mark.asyncio
async def test_a_superadmin_never_touches_the_story_cache_and_audits_every_generation(story_cache):
    """#19860: two consecutive superadmin generates each audit the root read; no cache read, no cache write."""
    _, get, put = story_cache
    facts = [_fact("p1", 0.5)]
    root = _authenticated_principal("root", None, [], True)
    audit = AsyncMock(return_value=True)
    gen = EssentialStoryGenerator()
    with (
        patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=_patch_kb(facts))),
        patch("knowledge.root_read.audit_admin_read", audit),
    ):
        first = await gen.generate("default", principal=root)
        second = await gen.generate("default", principal=root)
    assert "content-p1" in first and first == second
    assert audit.await_count == 2
    get.assert_not_awaited()
    put.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_rebuild_yields_an_empty_story_and_leaves_no_slot(story_cache):
    gen = EssentialStoryGenerator()
    boom = AsyncMock(side_effect=RuntimeError("scan failed"))
    with patch.object(gen, "_rebuild", boom):
        assert await gen.generate("default", principal=ALICE) == ""
        assert await gen.generate("default", principal=ALICE) == ""
    assert boom.await_count == 2 and not es._REBUILDS._tasks


@pytest.mark.asyncio
async def test_generate_serves_a_fresh_story_without_scanning_the_store():
    gen = EssentialStoryGenerator()
    scan = AsyncMock(side_effect=AssertionError("hot path must not scan"))
    with (
        patch.object(es, "_trusted_epoch", AsyncMock(return_value="e1")),
        patch.object(EssentialStoryGenerator, "_get_story", AsyncMock(return_value="## Essential Context\n[x] y")),
        patch.object(gen, "_fetch_top_facts", scan),
    ):
        assert await gen.generate("default", principal=ALICE) == "## Essential Context\n[x] y"
    scan.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_rebuild_to_the_others(story_cache):
    """#22597: one caller's cancel neither stops the shared rebuild nor starts a second one."""
    gen = EssentialStoryGenerator()
    gate = asyncio.Event()

    async def _slow(*_a, **_k):
        await gate.wait()
        return [_fact("x", 0.5)]

    fetch = AsyncMock(side_effect=_slow)
    with patch.object(gen, "_fetch_top_facts", fetch):
        first, second = (asyncio.ensure_future(gen.generate("default", principal=ALICE)) for _ in range(2))
        for _ in range(3):
            await asyncio.sleep(0)
        first.cancel()
        gate.set()
        story = await asyncio.wait_for(second, 5)
    assert first.cancelled() and "content-x" in story and fetch.await_count == 1
