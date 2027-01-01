# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A shared in-flight task has ONE home: ``autobot_shared.single_flight`` (#22597).

The copied shape: a task is created, kept in a slot that outlives the call, and later callers await it. Each
copy had its own slot clearing, exception retrieval and loop check, so a fix to one never reached the rest.

A slot is an attribute, a subscript, a ``global`` name or a ``setattr`` target; a spawn is ``create_task``,
``ensure_future`` or ``fire_and_forget``. Only modules that put a spawned task in a slot are judged, and a
function in one is reported when it does any of these:

* calls ``shield`` on a slot, on a local it put into or read out of one, or on a call to a plain (not async)
  function of the module that returns such a task;
* itself puts a spawned task in a slot, lets later callers join it (an ``if`` that tests the slot decides whether
  to spawn or to wait), and waits on that slot's task: a bare ``await``, ``asyncio.wait`` or ``asyncio.wait_for``.
  A task it also ``.cancel()``s is left out (cancel, await, respawn).

A task that only one caller awaits and a background task nobody waits on are not reported.

NOT seen, stated: a future from ``run_in_executor`` or ``create_future`` (mostly one caller's own work, or a
reply that one caller waits for); a bare or ``wait`` form in a function other than the one that spawns;
``asyncio.gather`` or ``as_completed``; a slot filled in one module and awaited in another; a task kept in a
list or a set; any form built on an ``asyncio.Lock`` with a re-check. No detector judges those locks; their lock
bodies were sorted once (2026-12-29) into these classes, plus the rows of ``_JUDGED_DIFFERENT``:

* No ``await`` while the lock is held: the body runs in one step of the loop, so nothing is ever in flight.
* Serialised operations (writes, sends, moves, clean-ups, taking a resource): each caller does its own work and
  gets its own result; the test under the lock guards that work, it does not fetch another caller's.
* One-time setup of a singleton, client, pool, session, model or collection. NOT MIGRATED: this is the same
  intent as single flight, in lock form. What a waiter gets after a failed or cancelled setup differs per site
  (it runs the setup again, or finds what the first one left behind), so each move is its own change. A NEW
  async one belongs in ``autobot_shared.singleton_factory``.

``_DEFERRED`` lists copies not migrated yet, exact in both directions; it is empty now. The detector is proven by
the planted copies of ``test_the_detector_flags_each_planted_copy``, one per shape above, each of which it must
report, and by the clean sources it must not. ``_JUDGED_DIFFERENT`` records sites that look alike and are not copies, so the next reader does not
re-open them; a row whose file or name is gone fails.
"""

from __future__ import annotations

import ast
import functools
import re

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_HOME = "autobot_shared/single_flight.py"
_SPAWNERS = {"create_task", "ensure_future", "fire_and_forget"}
_SKIP = re.compile(r"(^|/)(repo_tests|tests|testkit|node_modules|e2e)/|(_test\.py|/test_[^/]*\.py|conftest\.py)$")

#: Proof of reach: the home and one file of each large Python tree must be among the files swept.
_ANCHORS = frozenset(
    {
        _HOME,
        "autobot-backend/main.py",
        "autobot-slm-backend/main.py",
        "autobot-npu-worker/resources/windows-npu-worker/app/async_compat.py",
        "autobot-infrastructure/shared/scripts/startup_coordinator.py",
        "pipeline-scripts/check_workflow_path_filters.py",
        "scripts/python_file_size_known_large.py",
        "tools/lint/_scan_helpers.py",
    }
)

#: Copies still to migrate: (file, function) -> what blocks it. This table only shrinks.
_DEFERRED: dict[tuple[str, str], str] = {}

#: Looks like single flight, judged a different thing: (file, name defined there) -> why.
_JUDGED_DIFFERENT = {
    ("autobot-backend/chat_history/rolling_summary.py", "_RefreshLock"): (
        "cross-process Redis lock; the loser returns False and shares no result"
    ),
    ("autobot-backend/llm_shared/provider_token_refresh.py", "single_flight_refresh"): (
        "each caller's read/refresh uses its own DB session, so a shared task could outlive it; waiters re-read"
    ),
    ("autobot-backend/knowledge/connectors/credential_store.py", "refresh_lease"): "cross-worker Redis lease",
    ("autobot-backend/plugin_enable_state.py", "cached_decisions"): (
        "lock and re-check: a waiter re-reads after a write, a shared task would hand it the stale read"
    ),
    ("autobot-backend/api/codebase_analytics/endpoints/shared.py", "_auto_index_inflight"): (
        "dedupe set; later callers return at once"
    ),
    ("autobot-backend/knowledge/retrieval_invalidation.py", "invalidation_pending"): (
        "a flag; callers that lose do not wait"
    ),
    ("autobot_shared/redis_scan.py", "cached_count"): "lock and re-check that serves the stale count on failure",
    ("autobot-backend/config/async_ops.py", "load_config_async"): (
        "its lock is also save_config_async's: a load waits for a write and reads after it"
    ),
    ("autobot-backend/api/monitoring.py", "_fetch_alertmanager_alerts"): (
        "lock around a TTL cache; every failure serves the stale alerts, so no waiter gets an exception"
    ),
    ("autobot-slm-backend/api/performance.py", "_get_prometheus_metrics_text"): (
        "lock and re-check; the load uses the caller's DB session, which a shared task could outlive"
    ),
    ("autobot-backend/media/audio/recorded_model.py", "_background_load"): (
        "a thread load shared as a concurrent Future: it must outlive every event loop, and sync callers read it"
    ),
    ("autobot-infrastructure/autobot-npu-worker/docker/npu_model_manager.py", "prefetch_model"): (
        "prefetch hand-off: one loader pops the future; a second prefetch returns at once"
    ),
    ("autobot-backend/services/backend_restart.py", "schedule_backend_restart"): (
        "later requests join a scheduled action; nobody awaits its result"
    ),
    ("autobot-backend/agents/browser/captcha_solve_first.py", "_escalations"): (
        "one background escalation per session; nobody awaits it"
    ),
    ("autobot-backend/knowledge/search_components/keyword_search.py", "request_refresh"): (
        "coalesced background recompute; only a flush at exit waits for it"
    ),
}

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "attr", None) or getattr(node.func, "id", "")


def _is_slot(node: ast.AST, global_names: set[str]) -> bool:
    if isinstance(node, (ast.Attribute, ast.Subscript)):
        return True
    return isinstance(node, ast.Name) and node.id in global_names


def _slot_key(node: ast.AST, global_names: set[str]) -> str | None:
    """Which slot *node* reads or writes: ``self._task``, or the container of ``d[k]`` / ``d.get(k)``."""
    if _call_name(node) == "getattr" and len(node.args) > 1:
        return f"{ast.unparse(node.args[0])}.@{ast.unparse(node.args[1])}"
    if _call_name(node) == "get" and isinstance(node.func, ast.Attribute):
        return ast.unparse(node.func.value)
    if not _is_slot(node, global_names):
        return None
    return ast.unparse(node.value if isinstance(node, ast.Subscript) else node)


class _Function:
    """What one function does with spawned tasks and slots."""

    def __init__(self, fn: ast.AST) -> None:
        self.fn = fn
        self.nodes = list(ast.walk(fn))
        self.globals = {name for n in self.nodes if isinstance(n, ast.Global) for name in n.names}
        assigns = [n for n in self.nodes if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None]
        self.assigns = [(n.targets if isinstance(n, ast.Assign) else [n.target], n.value) for n in assigns]
        self.spawned = {
            t.id for ts, v in self.assigns if _call_name(v) in _SPAWNERS for t in ts if isinstance(t, ast.Name)
        }
        self.into: set[str] = set()  # slots that receive a spawned task here
        self.stored: set[str] = set()  # locals written to a slot here
        self._collect_writes()

    def _collect_writes(self) -> None:
        for targets, value in self.assigns:
            spawns = _call_name(value) in _SPAWNERS or getattr(value, "id", None) in self.spawned
            for target in (t for t in targets if _is_slot(t, self.globals)):
                if isinstance(value, ast.Name):
                    self.stored.add(value.id)
                if spawns:
                    self.into.add(_slot_key(target, self.globals))
                    self.stored |= {t.id for t in targets if isinstance(t, ast.Name)}  # d[k] = task = spawn()
        for call in (n for n in self.nodes if _call_name(n) == "setattr" and len(n.args) == 3):
            if isinstance(call.args[2], ast.Name):
                self.stored.add(call.args[2].id)
                if call.args[2].id in self.spawned:
                    self.into.add(f"{ast.unparse(call.args[0])}.@{ast.unparse(call.args[1])}")

    def read_from(self, slots: set[str] | None) -> set[str]:
        """Locals assigned from a slot: any slot, or one of *slots*."""
        names: set[str] = set()
        for targets, value in self.assigns:
            key = _slot_key(value, self.globals)
            if key is not None and (slots is None or key in slots):
                names |= {t.id for t in targets if isinstance(t, ast.Name)}
        return names

    def shields(self, returners: set[str]) -> bool:
        linked = self.read_from(None) | self.stored
        return any(
            _is_slot(arg, self.globals) or getattr(arg, "id", None) in linked or _call_name(arg) in returners
            for n in self.nodes
            if _call_name(n) == "shield"
            for arg in n.args[:1]
        )

    def _awaited(self):
        """Expressions waited on by a bare ``await``, ``asyncio.wait`` or ``asyncio.wait_for``."""
        for node in self.nodes:
            if isinstance(node, ast.Await) and not isinstance(node.value, ast.Call):
                yield node.value
            elif _call_name(node) in {"wait", "wait_for"} and node.args:
                if ast.unparse(node.func).startswith("asyncio.") or isinstance(node.func, ast.Name):
                    first = node.args[0]
                    yield from first.elts if isinstance(first, (ast.Set, ast.List, ast.Tuple)) else [first]

    def _joins_own_slot(self) -> bool:
        """An ``if`` that tests the slot decides whether to spawn or to wait; without it no caller joins."""
        read = self.read_from(self.into) | self.into  # ``if key not in _INFLIGHT`` names the container itself
        return any(
            any(getattr(t, "id", None) in read or _slot_key(t, self.globals) in self.into for t in ast.walk(n.test))
            and any(isinstance(b, ast.Await) or _call_name(b) in _SPAWNERS for s in n.body for b in ast.walk(s))
            for n in self.nodes
            if isinstance(n, ast.If)
        )

    def waits_on_own_slot(self) -> bool:
        if not self.into or not self._joins_own_slot():
            return False
        held = (self.spawned & self.stored) | self.read_from(self.into)
        cancelled = {ast.unparse(n.func.value) for n in self.nodes if _call_name(n) == "cancel" and not n.args}
        return any(
            (getattr(e, "id", None) in held or _slot_key(e, self.globals) in self.into)
            and ast.unparse(e) not in cancelled
            for e in self._awaited()
        )

    def returns_slot_task(self, module_slots: set[str]) -> bool:
        """A plain function handing a slot-held task to its caller."""
        if not isinstance(self.fn, ast.FunctionDef):
            return False
        linked = self.read_from(module_slots) | self.stored
        return any(
            getattr(n.value, "id", None) in linked or _slot_key(n.value, self.globals) in module_slots
            for n in self.nodes
            if isinstance(n, ast.Return) and n.value is not None
        )


def copies_in(source: str) -> list[str]:
    """Names of the functions in *source* that hand-roll a shared task."""
    tree = parse_cache.parse(source)
    functions = [_Function(n) for n in ast.walk(tree) if isinstance(n, _FUNCTIONS)]
    slots = set().union(*(f.into for f in functions))
    if not slots:
        return []
    returners = {f.fn.name for f in functions if f.returns_slot_task(slots)}
    return sorted({f.fn.name for f in functions if f.shields(returners) or f.waits_on_own_slot()})


def defines(source: str, name: str) -> bool:
    """True when *source* defines or assigns *name* (function, class or variable)."""
    return any(
        (isinstance(n, (*_FUNCTIONS, ast.ClassDef)) and n.name == name)
        or (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name)
        for n in ast.walk(parse_cache.parse(source))
    )


@functools.lru_cache(maxsize=1)
def _sweep() -> tuple[set[tuple[str, str]], frozenset[str]]:
    root = repo_root()
    files = frozenset(rel for rel in tracked_paths(root, "*.py") if not _SKIP.search(rel))
    found: set[tuple[str, str]] = set()
    for rel in files:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if any(spawner in text for spawner in _SPAWNERS):
            found |= {(rel, name) for name in copies_in(text)}
    return found, files


def test_no_hand_rolled_single_flight_outside_the_home() -> None:
    found, files = _sweep()
    reached = _ANCHORS & files
    assert len(reached) == len(_ANCHORS), f"the sweep did not reach: {sorted(_ANCHORS - files)}"
    assert not found - set(_DEFERRED), f"use SingleFlight from {_HOME} (#22597): {sorted(found - set(_DEFERRED))}"
    assert not set(_DEFERRED) - found, f"migrated or gone; delete the rows: {sorted(set(_DEFERRED) - found)}"


def test_every_judged_site_still_exists() -> None:
    root = repo_root()
    gone = sorted(
        (rel, name)
        for rel, name in _JUDGED_DIFFERENT
        if not (root / rel).is_file() or not defines((root / rel).read_text(encoding="utf-8"), name)
    )
    assert not gone, f"_JUDGED_DIFFERENT rows whose site is gone; delete or move them: {gone}"


def test_a_row_whose_name_is_gone_is_noticed() -> None:
    source = "class _Lock:\n    pass\nasync def refresh():\n    pass\n_inflight: set = set()\n"
    for name in ("_Lock", "refresh", "_inflight"):
        assert defines(source, name), name
    assert not defines(source, "gone")


_DICT = (
    "async def get(key):\n    task = _INFLIGHT.get(key)\n    if task is None:\n"
    "        task = asyncio.ensure_future(build(key))\n        _INFLIGHT[key] = task\n"
    "    return await asyncio.shield(task)\n"
)
_ATTRIBUTE = (
    "class C:\n    async def get(self):\n        if self._task is None:\n"
    "            self._task = loop.create_task(self._build())\n        return await asyncio.shield(self._task)\n"
)
_SETATTR = (
    "async def get(kb):\n    task = getattr(kb, SLOT, None)\n    if task is None:\n"
    "        task = asyncio.ensure_future(load(kb))\n        setattr(kb, SLOT, task)\n"
    "    return await asyncio.shield(task)\n"
)
_GLOBAL = (
    "async def get():\n    global _loading\n    if _loading is None:\n"
    "        _loading = asyncio.ensure_future(load())\n    return await shield(_loading)\n"
)
_SPLIT = (
    "class C:\n    def _start(self):\n        self._task = asyncio.create_task(build())\n"
    "    async def get(self):\n        task = self._task\n        return await asyncio.shield(task)\n"
)


_WAIT = (
    "async def get(key):\n    task = D.get(key)\n    if task is None:\n"
    "        task = D[key] = asyncio.create_task(build())\n    await asyncio.wait((task,))\n"
    "    return task.result()\n"
)
_WAIT_FOR = (
    "class C:\n    async def get(self):\n        if self._task is None:\n"
    "            self._task = asyncio.create_task(build())\n        return await asyncio.wait_for(self._task, 5)\n"
)
_BARE = (
    "async def get(key):\n    task = _PENDING.get(key)\n    if task is None:\n"
    "        task = _PENDING[key] = asyncio.create_task(build())\n    return await task\n"
)
_EARLY_RETURN = (
    "class C:\n    async def get(self):\n        if self._task is not None:\n            return await self._task\n"
    "        self._task = asyncio.create_task(build())\n        return await self._task\n"
)
_NOT_IN = (
    "async def get(key):\n    if key not in _INFLIGHT:\n"
    "        _INFLIGHT[key] = asyncio.create_task(build())\n    return await _INFLIGHT[key]\n"
)
_HANDED_BACK = (
    "def live():\n    global _p\n    if _p is None:\n        _p = fire_and_forget(run(), name='x')\n"
    "    return _p\nasync def get():\n    await asyncio.wait_for(asyncio.shield(live()), 5)\n"
)


def test_the_detector_flags_each_planted_copy() -> None:
    for source in (
        _DICT,
        _ATTRIBUTE,
        _SETATTR,
        _GLOBAL,
        _SPLIT,
        _WAIT,
        _WAIT_FOR,
        _BARE,
        _EARLY_RETURN,
        _NOT_IN,
        _HANDED_BACK,
    ):
        assert copies_in(source) == ["get"], source


def test_the_detector_leaves_ordinary_tasks_alone() -> None:
    clean = (
        # One caller's own task, shielded from that caller's cancel.
        "async def f():\n    task = asyncio.ensure_future(write())\n    await asyncio.shield(task)\n",
        # The same, in a module that also keeps a background task in a slot.
        "class C:\n    async def start(self):\n        self._loop = asyncio.create_task(self._run())\n"
        "    async def flush(self):\n        cleanup = asyncio.ensure_future(self._unmark())\n"
        "        await asyncio.shield(cleanup)\n",
        # A background task kept in a registry and never waited on.
        "async def f(key):\n    _TASKS[key] = asyncio.create_task(work(key))\n",
        # A shield of a fresh coroutine.
        "async def f(lease):\n    await asyncio.shield(lease.release())\n",
        # Cancel the old worker, wait for it to end, start another.
        "async def f(ctx):\n    worker = ctx.get('w')\n    worker.cancel()\n    await worker\n"
        "    ctx['w'] = asyncio.create_task(run())\n",
        # Shutdown waits for a task another function started.
        "class C:\n    def start(self):\n        self._t = asyncio.create_task(run())\n"
        "    async def stop(self):\n        await self._t\n",
        # One caller under a lock; the slot only shows what runs, so it can be cancelled from outside.
        "async def f(s):\n    task = asyncio.ensure_future(run())\n    s.running = task\n    try:\n"
        "        return await task\n    finally:\n        if s.running is task:\n            s.running = None\n",
        # Short-lived local tasks of one call.
        "async def f(self):\n    self._bg = asyncio.create_task(tick())\n    one = asyncio.create_task(a())\n"
        "    await asyncio.wait({one})\n",
    )
    for source in clean:
        assert copies_in(source) == [], source
