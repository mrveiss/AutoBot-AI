# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The memory lifecycle view reads and never writes (#12631, umbrella #12630).

The endpoint exists so an operator can see what the nightly decay would delete
before enabling it. That makes two properties load-bearing:

* **It must never delete.** A preview that mutates is not a preview.
* **The preview must agree with the deleter.** If "would this be pruned" were
  computed separately from "prune this", an operator could approve a list that
  does not match what runs. So the tests drive the real predicate rather than a
  restatement of it.

The sections are also asserted to degrade *independently*: one unreachable store
must not blank the half that is readable, because an empty payload cannot be told
apart from a system that genuinely has no facts.
"""

from __future__ import annotations

import inspect
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest

pytest.importorskip("fastapi")

from api import memory_lifecycle  # noqa: E402
from knowledge import facts as facts_mod  # noqa: E402

_NOW = datetime(2026, 8, 19, tzinfo=timezone.utc)
_EPOCH = _NOW - timedelta(days=400)


def _fact(fact_id: str, *, quality: float, access: int, age_days: int, protected: bool = False) -> Dict[str, Any]:
    created = _NOW - timedelta(days=age_days)
    meta: Dict[str, Any] = {
        "quality_score": quality,
        "access_count": access,
        "last_accessed": (created + timedelta(days=1)).isoformat(),
        "timestamp": created.isoformat(),
    }
    if protected:
        # A real protection marker: `unique_key` denotes deliberately curated
        # knowledge, which a low access_count must not condemn (#12554).
        meta["unique_key"] = f"curated:{fact_id}"
    return {"fact_id": fact_id, "content": f"fact {fact_id}", "timestamp": created.isoformat(), "metadata": meta}


class _FakeKB:
    """A stateful stand-in that records whether anything tried to delete.

    Stateful rather than a MagicMock on purpose: with a mock, "the store still
    holds every fact" and "nothing was ever asked for" look identical, so the
    read-only assertion would pass against an endpoint that deleted everything.
    """

    def __init__(self, facts: List[Dict[str, Any]]):
        self._facts = {f["fact_id"]: f for f in facts}
        self.deletes: List[str] = []

    def ensure_initialized(self) -> None:
        """The real prune path calls this first; the fake is always ready."""

    def count(self) -> int:
        return len(self._facts)

    async def get_all_facts(self, limit: int = 5000, raise_on_error: bool = False) -> List[Dict[str, Any]]:
        return list(self._facts.values())[:limit]

    async def delete_fact(self, fact_id: str) -> bool:  # pragma: no cover - must not run
        self.deletes.append(fact_id)
        self._facts.pop(fact_id, None)
        return True

    # The two helpers and the prune path are the REAL implementations, bound to
    # this fake's storage — so the preview exercises the shipped predicate.
    async def list_facts_with_usage(self, limit: int = 5000):
        from knowledge.facts import FactsMixin

        return await FactsMixin.list_facts_with_usage(self, limit=limit)

    @staticmethod
    def prune_config_snapshot():
        from knowledge.facts import FactsMixin

        return FactsMixin.prune_config_snapshot()

    def _prune_candidate_details(self, facts, quality_floor, cutoff, epoch):
        from knowledge.facts import FactsMixin

        return FactsMixin._prune_candidate_details(self, facts, quality_floor, cutoff, epoch)

    def _schedule_bm25_refresh(self):  # pragma: no cover - not exercised by a dry run
        pass

    async def consolidate_facts(self, **kwargs):
        from knowledge.facts import FactsMixin

        return await FactsMixin.consolidate_facts(self, **kwargs)


@pytest.fixture
def seeded():
    """Three facts: one hot, one cold-but-protected, one genuinely prunable."""
    return _FakeKB(
        [
            _fact("hot", quality=0.9, access=40, age_days=300),
            _fact("protected", quality=0.01, access=0, age_days=300, protected=True),
            _fact("prunable", quality=0.01, access=0, age_days=300),
        ]
    )


@pytest.mark.asyncio
async def test_the_preview_never_deletes(seeded, monkeypatch):
    """The invariant. A preview that mutates is not a preview."""
    monkeypatch.setattr("knowledge.get_knowledge_base", lambda: _async(seeded), raising=False)
    before = seeded.count()

    section = await _decay_with(seeded, monkeypatch)

    assert seeded.deletes == [], f"the preview deleted {seeded.deletes}"
    assert seeded.count() == before
    assert "prune_preview" in section


@pytest.mark.asyncio
async def test_the_preview_lists_the_fact_the_deleter_would_remove(seeded, monkeypatch):
    """Agreement with the deleter, not merely a non-empty list.

    Driving the real predicate is the point: a preview computed by a second
    implementation could list a different set and nothing would notice.
    """
    section = await _decay_with(seeded, monkeypatch)
    previewed = {c["fact_id"] for c in section["prune_preview"]}
    assert previewed == {"prunable"}, f"preview disagrees with the predicate: {previewed}"


def _make_the_scan_fail(kb, monkeypatch) -> None:
    """The real ``get_all_facts`` over a store that does not answer: by default it turns that into an empty list."""

    async def _no_answer(*_args, **_kwargs):
        raise RuntimeError("store unreachable")
        yield  # an async generator, as the real stream is

    monkeypatch.setattr(facts_mod, "stream_facts", _no_answer)
    kb.redis = kb._process_fact_data = lambda *_args: None
    kb.get_all_facts = lambda **kwargs: facts_mod.FactsMixin.get_all_facts(kb, **kwargs)


@pytest.mark.asyncio
async def test_a_failed_scan_ranks_no_facts_and_says_so(seeded, monkeypatch):
    _make_the_scan_fail(seeded, monkeypatch)
    with pytest.raises(RuntimeError, match="store unreachable"):  # the route turns it into ``degraded``
        await _reinforcement_with(seeded, monkeypatch, limit=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("scan_limit,reached", [(3, True), (4, False)])
async def test_the_ranking_says_how_many_facts_it_covers(seeded, monkeypatch, scan_limit, reached):
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_SCAN_LIMIT", scan_limit)
    section = await _reinforcement_with(seeded, monkeypatch, limit=1)
    assert (section["facts_read"], section["scan_limit_reached"]) == (3, reached)


@pytest.mark.asyncio
@pytest.mark.parametrize("only_reports", [True, False])
async def test_the_section_says_whether_a_run_deletes(seeded, monkeypatch, only_reports):
    monkeypatch.setattr(memory_lifecycle, "FACTS_PRUNE_ONLY_REPORTS", only_reports)
    assert (await _decay_with(seeded, monkeypatch))["config"]["only_reports"] is only_reports


def test_the_nightly_task_and_the_page_read_the_same_switch():
    from knowledge import prune_mode
    from workers import consolidate_tasks

    assert consolidate_tasks.FACTS_PRUNE_ONLY_REPORTS is prune_mode.FACTS_PRUNE_ONLY_REPORTS
    assert "dry_run=FACTS_PRUNE_ONLY_REPORTS" in inspect.getsource(consolidate_tasks._run_facts_consolidation)


@pytest.mark.asyncio
async def test_without_a_client_the_last_run_is_unknown_not_never(seeded, monkeypatch):
    section = await _decay_with(seeded, monkeypatch)  # its Redis client is None
    assert (section["last_run"], section["last_run_unavailable"]) == (None, True)


@pytest.mark.asyncio
async def test_a_failed_scan_is_not_an_empty_preview(seeded, monkeypatch):
    """#12632: "nothing would be deleted" must not be what a store that did not answer looks like."""

    assert (await _decay_with(seeded, monkeypatch))["prune_candidates"] == 1
    _make_the_scan_fail(seeded, monkeypatch)
    section = await _decay_with(seeded, monkeypatch)
    assert (section["prune_preview"], section["prune_candidates"]) == ([], None)


@pytest.mark.asyncio
async def test_each_preview_entry_carries_the_values_that_qualified_it(seeded, monkeypatch):
    """Rule names tell an operator nothing they cannot read off the rule.

    The values tell them whether the floor is set where they meant it.
    """
    section = await _decay_with(seeded, monkeypatch)
    reasons = section["prune_preview"][0]["reasons"]
    assert any("below floor" in r for r in reasons)
    assert any("never recalled" in r for r in reasons)
    assert any("older than cutoff" in r for r in reasons)


@pytest.mark.asyncio
async def test_hot_and_cold_are_ordered_opposite_ways(seeded, monkeypatch):
    """Both ends are reported. Showing one would leave the other invisible,
    which is how this area went dark to begin with."""
    section = await _reinforcement_with(seeded, monkeypatch, limit=3)
    hot = [f["fact_id"] for f in section["hot"]]
    cold = [f["fact_id"] for f in section["cold"]]
    assert hot[0] == "hot", f"hottest fact is not first: {hot}"
    assert cold[0] != "hot", f"the hottest fact leads the cold list: {cold}"
    assert set(hot) == set(cold), "the two ends describe different fact sets"


@pytest.mark.asyncio
async def test_a_failing_section_does_not_blank_the_other(monkeypatch):
    """Independent degradation. A single try/except around both would return an
    empty payload, indistinguishable from a system with no facts."""

    async def _boom(*_a, **_k):
        raise RuntimeError("store unreachable")

    monkeypatch.setattr(memory_lifecycle, "_decay_section", _boom)
    monkeypatch.setattr(
        memory_lifecycle,
        "_reinforcement_section",
        lambda limit: _async({"hot": [{"fact_id": "x"}], "cold": []}),
    )

    body = await memory_lifecycle.get_memory_lifecycle.__wrapped__(limit=5, admin_check=True)

    assert body["degraded"] is True
    assert body["reinforcement"]["hot"], "the readable half was blanked by the other half's failure"


@pytest.mark.asyncio
async def test_degraded_is_false_when_both_sections_answer(monkeypatch):
    """Guard the guard: if degraded were hardcoded true, every test above would
    still pass while the flag carried no information."""
    monkeypatch.setattr(memory_lifecycle, "_decay_section", lambda limit: _async({"last_run": "x"}))
    monkeypatch.setattr(memory_lifecycle, "_reinforcement_section", lambda limit: _async({"hot": [], "cold": []}))

    body = await memory_lifecycle.get_memory_lifecycle.__wrapped__(limit=5, admin_check=True)
    assert body["degraded"] is False


def _async(value):
    async def _inner(*_a, **_k):
        return value

    return _inner()


def _set_prune_epoch(monkeypatch) -> None:
    """Set the prune epoch on the live module constant; a reload would rebind FactsMixin for later tests (#22946)."""
    monkeypatch.setattr(facts_mod, "_FACTS_PRUNE_EPOCH", _EPOCH.isoformat())


async def _decay_with(kb, monkeypatch) -> Dict[str, Any]:
    monkeypatch.setattr("knowledge.get_knowledge_base", lambda: _async(kb), raising=False)
    monkeypatch.setattr(
        "autobot_shared.redis_client.get_async_redis_client",
        lambda **_k: _async(None),
        raising=False,
    )
    _set_prune_epoch(monkeypatch)
    return await memory_lifecycle._decay_section(limit=10)


async def _reinforcement_with(kb, monkeypatch, limit: int) -> Dict[str, Any]:
    monkeypatch.setattr("knowledge.get_knowledge_base", lambda: _async(kb), raising=False)
    return await memory_lifecycle._reinforcement_section(limit)


@pytest.mark.asyncio
async def test_a_last_run_failure_does_not_blank_the_rest_of_the_section(seeded, monkeypatch):
    """Independent degradation applies WITHIN the decay section too.

    Review found this section claimed independent degradation in its docstring
    while a Redis blip on the last-run key discarded the already-computed config
    and the not-yet-attempted preview — the coupling the top-level split exists
    to avoid, one level down.
    """
    monkeypatch.setattr("knowledge.get_knowledge_base", lambda: _async(seeded), raising=False)

    def _explode(**_k):
        raise RuntimeError("redis down")

    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", _explode, raising=False)
    _set_prune_epoch(monkeypatch)

    section = await memory_lifecycle._decay_section(limit=10)

    assert section["last_run"] is None
    assert section.get("last_run_unavailable") is True
    assert section["config"], "the config snapshot was discarded by an unrelated failure"
    assert {c["fact_id"] for c in section["prune_preview"]} == {"prunable"}


# ---------------------------------------------------------------------------
# #12631 review: the reader must read the database the writer writes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_last_run_is_read_from_the_database_the_writer_uses(seeded, monkeypatch):
    """The reader and the writer must agree on the logical Redis database.

    `memory:consolidate_facts:last_run` is written by
    `workers/consolidate_tasks.py` with ``database="analytics"``. This endpoint
    originally read it with ``database="main"`` — a different logical database,
    so the key was never found and ``last_run`` was permanently ``None``.

    That is a silent failure: the endpoint already answers ``None`` for "could
    not read it", so a wrong-database read is indistinguishable from a Redis
    blip. This PR exists because the key "had no readers"; a reader pointed at
    the wrong database is still no reader.

    Deliberately does NOT use `_decay_with`: that helper installs its own
    `get_async_redis_client` returning ``None``, which would overwrite the
    capture below and leave `requested` empty. The first version of this test
    did exactly that and failed for that reason, not because the fix was wrong.
    """
    requested: List[str] = []

    class _Client:
        async def get(self, _key):
            return b"2026-08-21T00:00:00+00:00"

    async def _capture(*_args, **kwargs):
        requested.append(kwargs.get("database"))
        return _Client()

    monkeypatch.setattr("knowledge.get_knowledge_base", lambda: _async(seeded), raising=False)
    _set_prune_epoch(monkeypatch)

    # Installed LAST so nothing overwrites it.
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", _capture, raising=False)

    section = await memory_lifecycle._decay_section(limit=10)

    assert requested, "the last-run lookup never asked for a Redis client"

    from workers import consolidate_tasks

    writer_src = inspect.getsource(consolidate_tasks._get_redis)
    writer_db = re.search(r'database="([a-z_]+)"', writer_src)
    assert writer_db, "could not determine the writer's database — repoint this test"

    assert requested[0] == writer_db.group(1), (
        f"the reader asked for database={requested[0]!r} but "
        f"workers/consolidate_tasks.py writes the key to "
        f"{writer_db.group(1)!r} — the key will never be found"
    )
    assert section.get("last_run"), "a readable last_run must be surfaced, not dropped"


def _enforced_limit_ceiling(router, path: str) -> int:
    """The ``le`` bound FastAPI actually enforces on ``limit`` for *path* -- not its source text."""
    from autobot_shared.api_routing.router_routes import effective_routes

    for mounted in effective_routes(router):
        if getattr(mounted.route, "path", None) == path:
            limit = next(p for p in mounted.route.dependant.query_params if p.name == "limit")
            return next(m.le for m in limit.field_info.metadata if getattr(m, "le", None) is not None)
    raise AssertionError(f"no route {path} on the router -- the check lost its target")


def test_the_node_limit_ceiling_is_the_shared_one_the_slm_proxy_uses():
    """#14887: the SLM proxy forwards `limit` unchanged, so the tiers must accept the same maximum.

    Both bind to ``QueryDefaults.MAX_SEARCH_LIMIT``; the SLM side asserts the same in
    ``autobot-slm-backend/tests/api/test_memory_lifecycle_proxy_12632_test.py``. The
    prune-preview bound is a separate constant on purpose and is not checked here.
    """
    from autobot_shared.ssot_constants import QueryDefaults

    assert _enforced_limit_ceiling(memory_lifecycle.router, "/lifecycle") == QueryDefaults.MAX_SEARCH_LIMIT


def test_the_node_limit_ceiling_is_bound_to_the_constant_not_a_matching_literal():
    """#14887 existed because a hard-coded 100 coincided with the shared constant.

    The value comparison above cannot see that recurrence: ``le=100`` equals
    ``MAX_SEARCH_LIMIT`` today and passes. This asserts the source binds ``le``
    to the attribute itself, so a literal fails even while it agrees.
    """
    import ast

    tree = ast.parse(inspect.getsource(memory_lifecycle))
    handler = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and any("/lifecycle" in ast.unparse(d) for d in node.decorator_list)
    )
    args = handler.args.args
    default = handler.args.defaults[[a.arg for a in args].index("limit") - (len(args) - len(handler.args.defaults))]
    le = next(kw.value for kw in default.keywords if kw.arg == "le")
    assert ast.unparse(le) == "QueryDefaults.MAX_SEARCH_LIMIT", f"limit ceiling is {ast.unparse(le)}, not the constant"
