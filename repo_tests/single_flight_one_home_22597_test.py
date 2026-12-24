# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A shared, shielded in-flight task has ONE home: ``autobot_shared.single_flight`` (#22597).

The copied shape: a task is created, kept in a slot that outlives the call, and later callers await it
through ``asyncio.shield``. Each copy had its own slot clearing, exception retrieval and loop check, so a
fix to one never reached the rest.

A function is reported when BOTH hold:

* its module stores a spawned task (``create_task`` / ``ensure_future`` / ``fire_and_forget``) in a slot:
  an attribute, a subscript, a ``global`` name or ``setattr``; and
* the function calls ``shield`` on a slot, or on a local it put into or read out of one.

A task that only one caller awaits (spawned into a local and shielded from that caller's cancel) and a
background task that is never shielded are not reported.

NOT seen, stated: a shared task awaited without ``shield``; one handed back by a helper and shielded at
the call (``shield(self._live())``); a slot filled in one module and shielded in another; a per-key
``asyncio.Lock`` with a re-check (a different mechanism: each waiter runs its own code); ``asyncio.wait``.

``_DEFERRED`` lists the copies not migrated yet and ``_OTHER_SEMANTICS`` reviewed non-copies. Both are
exact: a stale or a missing entry fails, so while ``_DEFERRED`` has rows they are also the live positive
control; the planted copies below stay when it is empty.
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
#: Floor on non-test Python files examined: finding nothing is also what a broken sweep reports.
MIN_FILES = 3500

#: Copies still to migrate: (file, function) -> what blocks it. This table only shrinks.
_DEFERRED = {
    ("autobot-backend/media/audio/chunked_transcription.py", "_load_model"): "file owned by the voice work (M7)",
    (
        "autobot_shared/redis_management/connection_manager.py",
        "_ensure_async_pool_exists",
    ): "open PR #23749 held the file",
}

#: Matched by shape but a different concept: (file, function) -> why.
_OTHER_SEMANTICS: dict[tuple[str, str], str] = {}

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "attr", None) or getattr(node.func, "id", "")


def _is_slot(node: ast.AST, global_names: set[str]) -> bool:
    if isinstance(node, (ast.Attribute, ast.Subscript)):
        return True
    return isinstance(node, ast.Name) and node.id in global_names


def _is_slot_read(node: ast.AST, global_names: set[str]) -> bool:
    if _call_name(node) == "getattr":
        return True
    if _call_name(node) == "get" and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return isinstance(node.func.value, (ast.Name, ast.Attribute))
    return _is_slot(node, global_names)


def _scan_function(fn: ast.AST) -> tuple[bool, bool]:
    """(stores a spawned task in a slot, shields a slot or a slot-linked local)."""
    nodes = list(ast.walk(fn))
    global_names = {name for n in nodes if isinstance(n, ast.Global) for name in n.names}
    spawned: set[str] = set()
    linked: set[str] = set()
    stored: set[str] = set()
    stores = False
    for node in (n for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = {t.id for t in targets if isinstance(t, ast.Name)}
        into_slot = any(_is_slot(t, global_names) for t in targets)
        if _call_name(node.value) in _SPAWNERS:
            spawned |= names
            stores |= into_slot
        if into_slot and isinstance(node.value, ast.Name):
            stored.add(node.value.id)
        if into_slot or _is_slot_read(node.value, global_names):
            linked |= names
    for call in (n for n in nodes if _call_name(n) == "setattr" and len(n.args) == 3):
        if isinstance(call.args[2], ast.Name):
            stored.add(call.args[2].id)
    linked |= stored
    shields = any(
        _is_slot(arg, global_names) or (isinstance(arg, ast.Name) and arg.id in linked)
        for n in nodes
        if _call_name(n) == "shield"
        for arg in n.args[:1]
    )
    return stores or bool(stored & spawned), shields


def copies_in(source: str) -> list[str]:
    """Names of the functions in *source* that hand-roll a shared shielded task."""
    tree = parse_cache.parse(source)
    scans = [(fn.name, *_scan_function(fn)) for fn in ast.walk(tree) if isinstance(fn, _FUNCTIONS)]
    if not any(stores for _, stores, _ in scans):
        return []
    return sorted({name for name, _, shields in scans if shields})


@functools.lru_cache(maxsize=1)
def _sweep() -> tuple[set[tuple[str, str]], list[str]]:
    root = repo_root()
    files = [rel for rel in tracked_paths(root, "*.py") if rel != _HOME and not _SKIP.search(rel)]
    found: set[tuple[str, str]] = set()
    for rel in files:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if "shield" in text:
            found |= {(rel, name) for name in copies_in(text)}
    return found, files


def test_no_hand_rolled_single_flight_outside_the_home() -> None:
    found, files = _sweep()
    assert len(files) >= MIN_FILES, f"the sweep reached only {len(files)} files"
    known = set(_DEFERRED) | set(_OTHER_SEMANTICS)
    assert not found - known, f"use SingleFlight from {_HOME} (#22597): {sorted(found - known)}"
    assert not known - found, f"table entries that match nothing; delete them: {sorted(known - found)}"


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


def test_the_detector_flags_each_planted_copy() -> None:
    for source in (_DICT, _ATTRIBUTE, _SETATTR, _GLOBAL, _SPLIT):
        assert copies_in(source) == ["get"], source


def test_the_detector_leaves_ordinary_tasks_alone() -> None:
    clean = (
        # One caller's own task, shielded from that caller's cancel.
        "async def f():\n    task = asyncio.ensure_future(write())\n    await asyncio.shield(task)\n",
        # The same, in a module that also keeps a background task in a slot.
        "class C:\n    async def start(self):\n        self._loop = asyncio.create_task(self._run())\n"
        "    async def flush(self):\n        cleanup = asyncio.ensure_future(self._unmark())\n"
        "        await asyncio.shield(cleanup)\n",
        # A background task kept in a registry and never shielded.
        "async def f(key):\n    _TASKS[key] = asyncio.create_task(work(key))\n",
        # A shield of a fresh coroutine.
        "async def f(lease):\n    await asyncio.shield(lease.release())\n",
    )
    for source in clean:
        assert copies_in(source) == [], source
