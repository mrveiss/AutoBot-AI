# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Work claims: overlap, mode conflicts, reentrancy, expiry, and atomicity (#15947).

Two halves, deliberately separated.

**Scope logic needs no Redis** and is tested directly — it is where the
false-positive lives (``path:a/b`` must not cover ``path:a/bc.py``), and a test
that needs a server to prove a string-prefix rule would not be run as often.

**Everything else needs a real ``EVAL``.** Acquire is a Lua script because
read-then-write in Python cannot promise "no two overlapping exclusive claims"
across workers, so a fake that stubs ``eval`` would assert the mock rather than
the guarantee. These use ``fakeredis[lua]``, which is in ``requirements-ci-test``
for exactly this (#11604), and skip rather than pass when it is absent — a
skipped test says nothing; a passing stub says something false.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import asdict

import pytest
import pytest_asyncio

from autobot_shared.coordination.work_claims import (
    CLAIM_PREFIX,
    CLAIM_TTL_S,
    FLAT_KINDS,
    RESERVED_KINDS,
    VALID_KINDS,
    ClaimConflict,
    ClaimConflictError,
    ClaimMode,
    HolderError,
    Scope,
    ScopeError,
    WorkClaim,
    decode_claim,
    list_claims,
    release_hold,
    release_scope,
    renew,
    try_acquire,
    work_claim,
)

try:
    import fakeredis
    import fakeredis.aioredis as fakeredis_async
except ImportError:  # pragma: no cover - environment without the extra
    fakeredis_async = None
    fakeredis = None  # type: ignore[assignment]


@pytest_asyncio.fixture
async def redis(monkeypatch):
    """Point work_claims at one fakeredis server shared by every call."""
    if fakeredis_async is None:
        pytest.skip("fakeredis[lua] not installed — Redis-backed claim tests need real EVAL")
    from autobot_shared.coordination import work_claims as mod

    client = fakeredis_async.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def _client(database: str = "main"):
        return client

    monkeypatch.setattr(mod, "get_async_redis_client", _client)
    yield client
    await client.flushall()


# ---------------------------------------------------------------------------
# Scope grammar — no Redis
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["nokind", "bogus:a/b", "path:", "path:a//b", "path:a/../b", "path:a/./b", "path:a/b c"],
)
def test_parse_rejects_unusable_scopes(raw):
    with pytest.raises(ScopeError):
        Scope.parse(raw)


def test_parse_accepts_every_valid_kind():
    """Every kind parses a path of the shape that kind is allowed to have.

    This used to assert `f"{kind}:a/b"` for EVERY kind, which quietly made a
    multi-segment flat scope part of the contract (review finding on #17380).
    It was not one: the module documents `issue` as "flat -- `issue:17091` has
    no subtree, so the segment is always exactly one", and `provider`/`cpu`/
    `queue` the same way.

    Accepting `issue:42/a` had a consequence. `overlaps` compares
    segment-aligned prefixes, so `issue:42/a` and `issue:42/b` do NOT overlap
    and both exclusive claims succeed -- on one issue, which is the collision
    the registry exists to prevent.

    #16951's ruling that flat kinds "need no special case" was about OVERLAP
    semantics, and it still holds: the overlap rule is untouched. What was
    missing is parse-time validation of the input it is given.
    """
    for kind in sorted(VALID_KINDS - FLAT_KINDS):
        assert Scope.parse(f"{kind}:a/b").kind == kind
    for kind in sorted(FLAT_KINDS):
        assert Scope.parse(f"{kind}:a").kind == kind


def test_a_flat_kind_refuses_a_subtree():
    """The hole itself: two exclusive claims on one issue.

    Without this, `issue:42/a` and `issue:42/b` are non-overlapping scopes and
    `try_acquire` grants both.
    """
    for kind in sorted(FLAT_KINDS):
        with pytest.raises(ScopeError, match="flat and takes exactly one"):
            Scope.parse(f"{kind}:42/a")


def test_the_flat_kinds_are_a_subset_of_the_valid_ones():
    """A flat kind that is not a valid kind would be dead configuration, and a
    valid kind wrongly listed as flat would reject legitimate subtrees."""
    assert FLAT_KINDS <= VALID_KINDS
    assert sorted(FLAT_KINDS) == ["cpu", "issue", "provider", "queue"]


def test_the_loop_above_covers_every_valid_kind():
    """A kind added to VALID_KINDS without a parse rule would pass silently.

    The loop is derived from VALID_KINDS rather than restated, so this pins the
    set itself -- the one thing deriving it cannot check (#17091).
    """
    assert sorted(VALID_KINDS) == [
        "config",
        "cpu",
        "device",
        "issue",
        "kb",
        "path",
        "project",
        "provider",
        "queue",
    ]


# ---------------------------------------------------------------------------
# Reserved kinds (#15957)
#
# `task` was rejected before this too -- by the generic "unknown scope kind"
# arm, the same answer a typo gets. So a test asserting only that `task:`
# raises would pass against the old code and pin nothing. These assert on the
# message, with a contrast case, because the message is the whole change.
# ---------------------------------------------------------------------------


def test_a_reserved_kind_names_where_it_belongs():
    """Refusing `task` must say it is reserved and point at task_claim."""
    with pytest.raises(ScopeError) as caught:
        Scope.parse("task:t-123")

    message = str(caught.value)
    assert "reserved" in message
    assert "task_claim" in message
    assert "unknown scope kind" not in message, "a decision must not read as a typo"


def test_an_unknown_kind_is_still_reported_as_unknown():
    """The contrast pair: the reserved arm must not swallow the generic one."""
    with pytest.raises(ScopeError) as caught:
        Scope.parse("bogus:a/b")

    message = str(caught.value)
    assert "unknown scope kind" in message
    assert "reserved" not in message


def test_no_kind_is_both_usable_and_refused():
    """A kind in both sets would be accepted by one reader and refused by another."""
    assert not set(RESERVED_KINDS) & VALID_KINDS


@pytest.mark.asyncio
async def test_listing_a_reserved_kind_is_refused_the_same_way(redis):
    """`list_claims` is a second entry point that names a kind.

    Before `_require_kind` it had its own copy of the check, so `task` could
    have been reserved in `Scope.parse` and merely unknown here. One helper for
    both is what makes the answer the same wherever the question is asked.
    """
    with pytest.raises(ScopeError, match="reserved"):
        await list_claims(kind="task")


def test_overlap_is_segment_aligned_not_string_prefix():
    """The false positive that makes a naive prefix check wrong."""
    parent = Scope.parse("path:a/b")
    assert parent.overlaps(Scope.parse("path:a/b/c.py"))
    assert Scope.parse("path:a/b/c.py").overlaps(parent)
    assert parent.overlaps(parent)
    # 'a/bc.py' starts with 'a/b' as a string and is a different tree.
    assert not parent.overlaps(Scope.parse("path:a/bc.py"))
    assert not Scope.parse("path:a/bc.py").overlaps(parent)


def test_overlap_never_crosses_kinds():
    assert not Scope.parse("path:a/b").overlaps(Scope.parse("kb:a/b"))


# ---------------------------------------------------------------------------
# Mode matrix — all four pairs
# ---------------------------------------------------------------------------


async def _acquire(scope, agent, task="t", mode=ClaimMode.EXCLUSIVE, **kw):
    return await try_acquire(scope, agent_id=agent, task_id=task, mode=mode, intent="test", **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second", "compatible"),
    [
        (ClaimMode.SHARED, ClaimMode.SHARED, True),
        (ClaimMode.SHARED, ClaimMode.EXCLUSIVE, False),
        (ClaimMode.EXCLUSIVE, ClaimMode.SHARED, False),
        (ClaimMode.EXCLUSIVE, ClaimMode.EXCLUSIVE, False),
    ],
)
async def test_mode_conflict_matrix(redis, first, second, compatible):
    assert isinstance(await _acquire("path:a/b", "agent-1", "t1", first), WorkClaim)
    outcome = await _acquire("path:a/b", "agent-2", "t2", second)
    assert isinstance(outcome, WorkClaim) is compatible


@pytest.mark.asyncio
async def test_two_shared_holders_coexist_independently(redis):
    """Both survive, both are listed, and each releases only its own.

    Asserting the second acquire's *return type* is not enough: with one claim
    key per scope path the second SHARED acquire overwrote the first holder's
    record entirely — same return type, first holder silently erased. The
    coexistence claim is about what is stored, so it has to be read back.
    """
    assert isinstance(await _acquire("path:a/b", "agent-1", "t1", ClaimMode.SHARED), WorkClaim)
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2", ClaimMode.SHARED), WorkClaim)

    holders = {(c.agent_id, c.task_id) for c in await list_claims("path")}
    assert holders == {("agent-1", "t1"), ("agent-2", "t2")}

    # Each holder owns its own record: one release leaves the other intact.
    assert await release_scope("path:a/b", agent_id="agent-1", task_id="t1") is True
    remaining = await list_claims("path")
    assert [(c.agent_id, c.task_id) for c in remaining] == [("agent-2", "t2")]

    # And the surviving SHARED holder still blocks an EXCLUSIVE acquire.
    assert isinstance(await _acquire("path:a/b", "agent-3", "t3", ClaimMode.EXCLUSIVE), ClaimConflict)


@pytest.mark.asyncio
async def test_renew_advances_the_advertised_expiry_not_only_the_ttl(redis):
    """A TTL extended without `expires_at` advertises a time already past.

    `list_claims` and every `ClaimConflict` read `expires_at`, so a refused
    agent told the holder expired seconds ago retries immediately against a
    claim that is still held — the opposite of what the refusal is for.
    """
    first = await _acquire("path:a/b", "agent-1", "t1", ttl_s=60)
    assert isinstance(first, WorkClaim)
    assert await renew("path:a/b", agent_id="agent-1", task_id="t1", ttl_s=3600) is True

    [held] = await list_claims("path")
    assert held.expires_at > first.expires_at

    conflict = await _acquire("path:a/b", "agent-2", "t2")
    assert isinstance(conflict, ClaimConflict)
    assert conflict.holder.expires_at == held.expires_at


@pytest.mark.asyncio
async def test_a_nested_work_claim_does_not_release_the_outer_scope(redis):
    """Reentrancy makes the inner block succeed; its exit must not free the scope.

    Otherwise the inner `finally` deletes the claim while the outer block is
    still writing, and another agent acquires the scope mid-write — the exact
    collision this module exists to prevent, produced by the module itself.
    """
    async with work_claim("path:a/b", agent_id="agent-1", task_id="t1", intent="outer"):
        async with work_claim("path:a/b", agent_id="agent-1", task_id="t1", intent="inner"):
            pass
        # Inner block has exited; the outer block still holds the scope.
        assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), ClaimConflict)
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), WorkClaim)


@pytest.mark.asyncio
async def test_a_sibling_work_claim_exiting_first_does_not_release_the_scope_the_other_uses(redis):
    """#23272: two sibling blocks of one holder share a claim; the claim goes with the last of them."""
    first = work_claim("path:a/b", agent_id="agent-1", task_id="t1", intent="first")
    second = work_claim("path:a/b", agent_id="agent-1", task_id="t1", intent="second")
    await first.__aenter__()
    await second.__aenter__()
    await first.__aexit__(None, None, None)
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), ClaimConflict)
    await second.__aexit__(None, None, None)
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), WorkClaim)


def test_decode_claim_ignores_a_key_a_newer_writer_added():
    claim = WorkClaim(
        scope="path:a/b", agent_id="a", task_id="t", mode="exclusive", intent="i", acquired_at="x", expires_at="y"
    )
    raw = json.dumps({**asdict(claim), "a_future_field": 7})

    assert decode_claim(raw) == claim


@pytest.mark.asyncio
async def test_release_hold_counts_holds_and_keeps_the_ttl_of_a_shared_claim(redis):
    await try_acquire("path:a/b", agent_id="agent-1", task_id="t1", intent="one")
    again = await try_acquire("path:a/b", agent_id="agent-1", task_id="t1", intent="two")
    assert again.holds == 2

    assert await release_hold("path:a/b", agent_id="agent-1", task_id="t1")
    [kept] = await list_claims("path")
    assert kept.holds == 1
    key = CLAIM_PREFIX.format(kind="path") + "a/b|agent-1|t1"
    assert 0 < await redis.pttl(key) <= CLAIM_TTL_S * 1000, "the shared claim lost its TTL"
    assert await release_hold("path:a/b", agent_id="agent-1", task_id="t1")
    assert await list_claims("path") == []
    assert not await release_hold("path:a/b", agent_id="agent-1", task_id="t1")


@pytest.mark.asyncio
async def test_conflict_names_the_holder_and_its_intent(redis):
    await try_acquire("path:a/b", agent_id="agent-1", task_id="t1", intent="refactor the loop")
    outcome = await try_acquire("path:a/b", agent_id="agent-2", task_id="t2", intent="rename")
    assert isinstance(outcome, ClaimConflict)
    assert outcome.holder.agent_id == "agent-1"
    assert outcome.holder.task_id == "t1"
    assert "refactor the loop" in outcome.holder.intent
    # A refusal the loser can act on, not a bare boolean (#15948).
    assert "agent-1" in str(outcome)


@pytest.mark.asyncio
async def test_a_child_scope_conflicts_with_a_held_parent(redis):
    await _acquire("path:autobot-backend/llc", "agent-1", "t1")
    outcome = await _acquire("path:autobot-backend/llc/budget.py", "agent-2", "t2")
    assert isinstance(outcome, ClaimConflict)


@pytest.mark.asyncio
async def test_a_parent_scope_conflicts_with_a_held_child(redis):
    await _acquire("path:autobot-backend/llc/budget.py", "agent-1", "t1")
    outcome = await _acquire("path:autobot-backend/llc", "agent-2", "t2")
    assert isinstance(outcome, ClaimConflict)


@pytest.mark.asyncio
async def test_a_sibling_scope_does_not_conflict(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    assert isinstance(await _acquire("path:a/c", "agent-2", "t2"), WorkClaim)


# ---------------------------------------------------------------------------
# Reentrancy — an agent must never deadlock against itself
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_same_holder_reacquiring_renews_rather_than_conflicting(redis):
    first = await _acquire("path:a/b", "agent-1", "t1")
    second = await _acquire("path:a/b", "agent-1", "t1")
    assert isinstance(second, WorkClaim)
    assert second.expires_at >= first.expires_at


@pytest.mark.asyncio
async def test_same_holder_may_claim_a_child_of_its_own_scope(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    assert isinstance(await _acquire("path:a/b/c.py", "agent-1", "t1"), WorkClaim)


@pytest.mark.asyncio
async def test_a_second_task_of_the_same_agent_is_not_the_same_holder(redis):
    """Reentrancy is keyed on (agent, task) — two tasks of one agent still collide."""
    await _acquire("path:a/b", "agent-1", "t1")
    assert isinstance(await _acquire("path:a/b", "agent-1", "t2"), ClaimConflict)


# ---------------------------------------------------------------------------
# Atomicity, expiry, ownership
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_overlapping_acquires_yield_exactly_one_winner(redis):
    scopes = ["path:a", "path:a/b", "path:a/b/c", "path:a/b/c/d"]
    results = await asyncio.gather(*(_acquire(s, f"agent-{i}", f"t{i}") for i, s in enumerate(scopes)))
    assert sum(isinstance(r, WorkClaim) for r in results) == 1


@pytest.mark.asyncio
async def test_an_expired_claim_neither_lists_nor_blocks(redis):
    await _acquire("path:a/b", "agent-1", "t1", ttl_s=10)
    assert len(await list_claims("path")) == 1
    await redis.delete("work_claims:c:path:a/b|agent-1|t1")  # what Redis TTL expiry leaves behind
    assert await list_claims("path") == []
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), WorkClaim)


@pytest.mark.asyncio
async def test_release_is_owner_checked(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    assert await release_scope("path:a/b", agent_id="agent-2", task_id="t2") is False
    assert isinstance(await _acquire("path:a/b", "agent-3", "t3"), ClaimConflict)
    assert await release_scope("path:a/b", agent_id="agent-1", task_id="t1") is True
    assert isinstance(await _acquire("path:a/b", "agent-3", "t3"), WorkClaim)


@pytest.mark.asyncio
async def test_renew_is_owner_checked_and_false_once_gone(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    assert await renew("path:a/b", agent_id="agent-2", task_id="t2") is False
    assert await renew("path:a/b", agent_id="agent-1", task_id="t1") is True
    await release_scope("path:a/b", agent_id="agent-1", task_id="t1")
    assert await renew("path:a/b", agent_id="agent-1", task_id="t1") is False


@pytest.mark.asyncio
async def test_list_claims_prunes_the_index_it_reads(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    await redis.delete("work_claims:c:path:a/b|agent-1|t1")
    await list_claims("path")
    assert await redis.smembers("work_claims:idx:path") == set()


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_work_claim_releases_on_a_raising_block(redis):
    with pytest.raises(ValueError):
        async with work_claim("path:a/b", agent_id="agent-1", task_id="t1", intent="x"):
            raise ValueError("boom")
    assert isinstance(await _acquire("path:a/b", "agent-2", "t2"), WorkClaim)


@pytest.mark.asyncio
async def test_work_claim_raises_a_conflict_carrying_the_holder(redis):
    await _acquire("path:a/b", "agent-1", "t1")
    with pytest.raises(ClaimConflictError) as excinfo:
        async with work_claim("path:a/b", agent_id="agent-2", task_id="t2", intent="x"):
            pass
    assert excinfo.value.conflict.holder.agent_id == "agent-1"


@pytest.mark.asyncio
async def test_adhoc_callers_do_not_share_one_task_identity(redis):
    """Two omitted task_ids must not accidentally satisfy each other's reentrancy."""
    async with work_claim("path:a/b", agent_id="agent-1", intent="first"):
        with pytest.raises(ClaimConflictError):
            async with work_claim("path:a/b", agent_id="agent-1", intent="second"):
                pass


# ---------------------------------------------------------------------------
# The two rules must agree with each other, not each with its own constants
# ---------------------------------------------------------------------------

_ALPHABET = ("a", "b", "ab")  # 'ab' is what makes a string-prefix check wrong
_KINDS = ("path", "kb")


def _bounded_scopes() -> list[str]:
    """Every scope over a deliberately tiny space: 2 kinds x 39 paths."""
    paths = ["/".join(combo) for depth in (1, 2, 3) for combo in itertools.product(_ALPHABET, repeat=depth)]
    return [f"{kind}:{path}" for kind in _KINDS for path in paths]


@pytest.mark.asyncio
async def test_python_and_lua_overlap_rules_agree_over_a_bounded_space(redis):
    """`Scope.overlaps` and the Lua state one rule twice — pin them to each other.

    Both are currently tested against their own hand-written cases, which is
    exactly what hides a divergence while each stays internally consistent
    (#15906). Testing them against a shared case *list* would only move that
    shared constant, so this is **exhaustive** over a bounded space instead:
    every ordered pair of 78 scopes, 6084 comparisons, no case list to agree
    with.

    The Python rule short-circuits on ``self.kind != other.kind``; the Lua never
    compares kinds at all, relying on each kind owning a separate index set and
    key prefix. Two kinds are in the space so that structural claim is tested
    rather than asserted.
    """
    scopes = _bounded_scopes()
    disagreements = []
    for left in scopes:
        for right in scopes:
            python_says = Scope.parse(left).overlaps(Scope.parse(right))
            held = await _acquire(left, "agent-1", "t1")
            assert isinstance(held, WorkClaim)
            outcome = await _acquire(right, "agent-2", "t2")
            lua_says = isinstance(outcome, ClaimConflict)
            if isinstance(outcome, WorkClaim):
                await release_scope(right, agent_id="agent-2", task_id="t2")
            await release_scope(left, agent_id="agent-1", task_id="t1")
            if python_says != lua_says:
                disagreements.append((left, right, python_says, lua_says))
    assert not disagreements, f"overlap rules disagree on {len(disagreements)} pairs: {disagreements[:5]}"


# ---------------------------------------------------------------------------
# Holder identity — validated because nothing else validates it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent", "task"), [("", "t"), ("a", ""), ("   ", "t"), ("a", "  ")])
async def test_empty_holder_identity_is_refused(redis, agent, task):
    with pytest.raises(HolderError):
        await try_acquire("path:a/b", agent_id=agent, task_id=task, intent="x")


@pytest.mark.asyncio
async def test_release_and_renew_also_refuse_an_empty_holder(redis):
    """Otherwise the ownership check could be satisfied by a blank identity."""
    for call in (release_scope, renew):
        with pytest.raises(HolderError):
            await call("path:a/b", agent_id="", task_id="")
