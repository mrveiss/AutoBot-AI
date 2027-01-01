# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A module that persists a concept has a ``store_authority`` entry, or is on the backlog (#17450).

``repo_tests/_persisted_concepts.py`` states what counts as a concept and what it cannot see.
A concept is declared when every module that persists it is a ``write_sites`` entry of
``autobot_shared/store_authority_durable.py`` or ``_volatile.py``, and a true cache is listed with its reason in
``_persisted_caches.py``. The rest, as of 2026-12-29, are in ``persisted_concepts_baseline.txt``,
which only shrinks; a moved store replaces its own line.
"""

from __future__ import annotations

import functools
import re
import sys
from pathlib import Path
from typing import Callable

import pytest
from repo_tests import _persisted_baseline
from repo_tests._paths import repo_root
from repo_tests._persisted_baseline import BASELINE, REACH, scan, sources, undeclared
from repo_tests._persisted_caches import TRUE_CACHES
from repo_tests._persisted_concepts import concept_scope, persisted_in
from repo_tests._ratchet_base import added_entries, base_text
from repo_tests._store_writes import _declared_write_sites

from tools.lint._comment_syntax import code_lines

REPO_ROOT = repo_root()
#: An entry that names a module, and in a process entry the store in it.
_PLACED = re.compile(r"(process|redis \?) ?([^:]+\.py):?(.*)")


@functools.lru_cache(maxsize=1)
def _scan() -> tuple[dict[str, frozenset[str]], int]:
    return scan(sources())


def _entries(text: str) -> list[str]:
    """The entry lines of a backlog *text*, in file order."""
    return [line.text.strip() for line in code_lines(text, name=BASELINE) if line.text.strip()]


def _baseline() -> set[str]:
    return set(_entries((REPO_ROOT / BASELINE).read_text(encoding="utf-8")))


def _is_move(old: re.Match[str], new: re.Match[str], there: Callable[[str], bool]) -> bool:
    """Same class and name, and the module kept its file name or, for a store, the old file is gone.

    A ``redis ?`` entry names nothing but its module, so only the file name can tie the two together.
    """
    same_file = old[2].rsplit("/", 1)[-1] == new[2].rsplit("/", 1)[-1]
    replaced = old[1] == "process" and not there(old[2])
    return (old[1], old[3]) == (new[1], new[3]) and (same_file or replaced)


def _not_moves(grown: list[str], removed: set[str], found: set[str], there: Callable[[str], bool]) -> list[str]:
    """The new entries no move pays for, one for one.

    A removed entry pays only when the store really left its module (*found* no longer has it, so
    declaring it pays for nothing) and the new one has the same class and name, in a module of the
    same file name or one replacing a file that is gone (*there* says whether a path still exists).
    """
    spare = [m for m in (_PLACED.fullmatch(e) for e in sorted(removed - found)) if m]
    paid: dict[int, re.Match[str]] = {}  # index in spare -> the new entry it pays for

    def pay(new: re.Match[str], seen: set[int]) -> bool:
        """Give *new* a removed entry, moving earlier payments over to others where that frees one."""
        for index, old in enumerate(spare):
            if index not in seen and _is_move(old, new, there):
                seen.add(index)
                if index not in paid or pay(paid[index], seen):
                    paid[index] = new
                    return True
        return False

    return [entry for entry in grown if not ((new := _PLACED.fullmatch(entry)) and pay(new, set()))]


def test_every_undeclared_concept_is_on_the_backlog() -> None:
    found, _ = _scan()
    new = sorted(undeclared(found, _declared_write_sites()) - _baseline())
    assert not new, (
        "persisted with no store_authority entry (#17450). Three ways out:\n"
        "  declare it: a Concept with the module in write_sites, in autobot_shared/store_authority_durable.py "
        "or _volatile.py\n"
        "  remove it: keep the value for the call only, or in a store already declared\n"
        "  true cache: one line in repo_tests/_persisted_caches.py, the concept and why losing it costs only time\n"
        "A moved store replaces its own backlog line; nothing else is added to the backlog.\n  "
        + "\n  ".join(f"{concept}  <- {', '.join(sorted(found[concept]))}" for concept in new)
    )


def test_the_backlog_has_no_entry_that_is_declared_or_gone() -> None:
    found, _ = _scan()
    stale = sorted(_baseline() - undeclared(found, _declared_write_sites()))
    assert not stale, f"no longer undeclared; delete from {BASELINE}:\n  " + "\n  ".join(stale)


def test_the_backlog_did_not_grow_against_the_base() -> None:
    """A set comparison with the base commit, so one entry swapped for another is also a raise."""
    before = base_text(REPO_ROOT, BASELINE)
    if before is None:  # the backlog is new at this head: there is nothing to compare with yet
        return
    current, base, (found, _) = _baseline(), set(_entries(before)), _scan()
    there = lambda path: (REPO_ROOT / path).is_file()  # noqa: E731
    grown = _not_moves(added_entries(frozenset(current), base), base - current, set(found), there)
    assert not grown, f"{BASELINE} only shrinks; declare these instead:\n  " + "\n  ".join(grown)


def test_every_listed_cache_is_found_and_has_a_reason() -> None:
    found, _ = _scan()
    stale = sorted(set(TRUE_CACHES) - set(found))
    assert not stale, "listed as caches but not found; delete them:\n  " + "\n  ".join(stale)
    assert all(reason.strip() for reason in TRUE_CACHES.values())


def test_a_listed_cache_is_not_a_finding() -> None:
    found = {"process m.py:_seen": frozenset({"m.py"})}
    assert undeclared(found, set(), {}) == set(found)
    assert undeclared(found, set(), {"process m.py:_seen": "rebuilt from the files it indexes"}) == set()


@pytest.mark.parametrize(
    ("grown", "removed", "found", "gone", "left"),
    [
        (["process b/t.py:T._x"], {"process a/t.py:T._x"}, set(), False, []),
        (["process b.py:T._x"], {"process a.py:T._x"}, set(), True, []),
        (["redis ?b/s.py"], {"redis ?a/s.py"}, set(), False, []),
        (["process b.py:_x"], {"process a.py:_x"}, set(), False, ["process b.py:_x"]),
        (["process b/t.py:_x"], {"process a/t.py:_x"}, {"process a/t.py:_x"}, False, ["process b/t.py:_x"]),
        (["process b.py:_x", "process c.py:_x"], {"process a.py:_x"}, set(), True, ["process c.py:_x"]),
        (["redis ?b.py"], {"redis ?a.py"}, set(), True, ["redis ?b.py"]),
        (["process b.py:_y"], {"process a.py:_x"}, set(), True, ["process b.py:_y"]),
        (["redis ?b.py"], {"process a.py:_x"}, set(), True, ["redis ?b.py"]),
        (["redis jobs:new"], {"redis jobs:old"}, set(), True, ["redis jobs:new"]),
        (["table new"], {"table old"}, set(), True, ["table new"]),
    ],
    ids=[
        "same-file-name",
        "file-replaced",
        "moved-writer",
        "other-file-still-there",
        "declared-not-moved",
        "one-for-one",
        "unnamed-writer-in-another-file",
        "other-name",
        "other-class",
        "new-family",
        "new-table",
    ],
)
def test_only_an_evident_move_pays_for_a_new_entry(
    grown: list[str], removed: set[str], found: set[str], gone: bool, left: list[str]
) -> None:
    assert _not_moves(grown, removed, found, lambda _: not gone) == left


def test_an_early_payment_gives_way_so_that_both_moves_are_paid() -> None:
    grown = ["process c/z.py:T._x", "process d/t.py:T._x"]
    removed = {"process a/t.py:T._x", "process b/z.py:T._x"}
    assert _not_moves(grown, removed, set(), lambda path: path != "a/t.py") == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("_labels = {}\ndef f(k, v):\n    _labels[k] = v\n", {"process m.py:_labels"}),
        ("_labels = {}\n_labels['a'] = 1\ndef f(k):\n    return _labels[k]\n", set()),
        ("def f(redis, name):\n    redis.set(name, 1)\n", {"redis ?m.py"}),
        ("def f(redis, name):\n    return redis.get(name)\n", set()),
    ],
    ids=["store-with-a-plain-name", "table-built-at-import", "unreadable-key-written", "unreadable-key-read"],
)
def test_any_store_and_any_unreadable_key_fails_the_guard(source: str, expected: set[str]) -> None:
    found, _ = scan(iter([("m.py", source)]))
    assert undeclared(found, set(), {}) == expected


@pytest.mark.parametrize(
    ("path", "product"),
    [
        ("autobot-backend/tools/tool_records.py", True),
        ("plugins/core-plugins/some-plugin/tools/run.py", True),
        ("autobot-backend/docs/render.py", True),
        ("tools/lint/_parse_cache.py", False),
        ("pipeline-scripts/check_something.py", False),
        ("docs/examples/client.py", False),
        ("autobot-backend/testkit/fakes.py", False),
    ],
)
def test_only_the_top_level_tool_folders_are_out_of_scope(path: str, product: bool) -> None:
    assert concept_scope(path) is product


def test_the_backlog_is_sorted_with_no_entry_twice() -> None:
    entries = _entries((REPO_ROOT / BASELINE).read_text(encoding="utf-8"))
    assert entries == sorted(set(entries))


@pytest.mark.parametrize("read", [0, 1])
def test_a_regeneration_that_read_too_little_leaves_the_backlog_alone(
    read: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backlog = tmp_path / BASELINE
    backlog.parent.mkdir(parents=True)
    backlog.write_text("table kept\n", encoding="utf-8")
    monkeypatch.setattr(_persisted_baseline, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_persisted_baseline, "sources", lambda ref=None: iter([("m.py", "")] * read))
    with pytest.raises(SystemExit, match="fewer than the floor"):
        _persisted_baseline.main([])
    assert backlog.read_text(encoding="utf-8") == "table kept\n"


def test_the_scan_is_not_empty() -> None:
    found, read = _scan()
    REACH.examined(REPO_ROOT)
    REACH.completed(read, REPO_ROOT)
    assert {concept.split()[0] for concept in found} == {"redis", "table", "process"}


def test_an_empty_backlog_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every concept declared or listed as a cache is the goal; the scan's reach is what must not be empty."""
    monkeypatch.setattr(sys.modules[__name__], "_baseline", set)
    test_the_scan_is_not_empty()


@pytest.mark.parametrize("module", ["autobot-backend/mcp_server/auth_throttle.py", "autobot_shared/idempotency.py"])
def test_the_two_concepts_of_the_issue_are_findings_without_their_declarations(module: str) -> None:
    """Known positive on the real tree: the pre-auth lockout and the idempotency record."""
    found, _ = _scan()
    hidden = undeclared(found, _declared_write_sites() - {module}) - _baseline()
    assert any(module in found[concept] for concept in hidden), f"{module} is invisible to the guard"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(redis_client, u):\n    redis_client.hset(f'quota:user:{u}', 'n', 1)\n", {"redis quota:user:*"}),
        ("KEY = 'jobs:queue'\ndef f(redis):\n    redis.lpush(KEY, 1)\n", {"redis jobs:queue"}),
        (
            "async def f(u):\n    r = await get_async_redis_client()\n    await r.incrbyfloat(_key(u), 1.0)\n"
            "def _key(u):\n    return f'spend:{u}'\n",
            {"redis spend:*"},
        ),
        (
            "async def f(self, k):\n    await asyncio.to_thread(self.redis_client.setex, f'seen:{k}', 9, 1)\n",
            {"redis seen:*"},
        ),
        ("class S:\n    def f(self, redis, key):\n        redis.set(key, 1)\n", {"redis ?m.py"}),
        ("class Row(Base):\n    __tablename__ = 'invoices'\n", {"table invoices"}),
        ("t = Table('links', Base.metadata)\n", {"table links"}),
        ("SQL = 'CREATE TABLE IF NOT EXISTS notes (id TEXT)'\n", {"table notes"}),
        ("_seen = {}\ndef f(k):\n    _seen[k] = 1\n", {"process m.py:_seen"}),
        (
            "class T:\n    def __init__(self):\n        self._ips = OrderedDict()\n"
            "    def f(self, ip):\n        self._ips[ip] = 1\n_throttle = T()\n",
            {"process m.py:T._ips"},
        ),
        (
            "class T:\n    def __init__(self):\n        self._jobs = []\n"
            "    def f(self, job):\n        self._jobs.append(job)\nget_t = lazy_singleton(T)\n",
            {"process m.py:T._jobs"},
        ),
        (
            "class T:\n    _by_name: dict = {}\n    def f(cls, n):\n        cls._by_name[n] = 1\n",
            {"process m.py:T._by_name"},
        ),
        ("def f(redis, kind):\n    redis.set(f'{kind}:state', 1)\n", {"redis ?m.py"}),
        ("import asyncio\n_seen = {}\nasync def f(k):\n    _seen[k] = asyncio.Event()\n", {"process m.py:_seen"}),
        ("_hooks = {}\ndef register(name, hook):\n    _hooks[name] = hook\n", {"process m.py:_hooks"}),
        ("_hooks = []\ndef add(h):\n    _hooks.append(h)\nadd(1)\ndef g(h):\n    add(h)\n", {"process m.py:_hooks"}),
        (
            "class T:\n    def __init__(self):\n        self._seen = {}\n"
            "    def f(self, k):\n        self._seen[k] = 1\nt = T()\n",
            {"process m.py:T._seen"},
        ),
        (
            "P = env_str('X_PREFIX', 'audit')\nHEAD = f'{P}:head'\ndef f(redis):\n    redis.set(HEAD, 1)\n",
            {"redis audit:head"},
        ),
        (
            "class A:\n    KEY = 'a:key'\n    def f(self, redis):\n        redis.set(self.KEY, 1)\n"
            "class B:\n    KEY = 'b:key'\n",
            {"redis a:key"},
        ),
        (
            "def f(redis):\n    async def g(pipe):\n        pipe.set('jobs:a', 1)\n    redis.hset(k(), 1)\n",
            {"redis jobs:a", "redis ?m.py"},
        ),
        (
            "from redis import Redis\nclient: Redis = get_client()\ndef f():\n    client.set('jobs:new', 1)\n",
            {"redis jobs:new"},
        ),
        (
            "def f(redis):\n    key = 'orders:pending'\n    redis.set(key, 1)\n"
            "    key = 'jobs:queue'\n    redis.set(key, 1)\n",
            {"redis orders:pending", "redis jobs:queue"},
        ),
        ("if True:\n    _seen = {}\ndef f(k):\n    _seen[k] = 1\n", {"process m.py:_seen"}),
        (
            "try:\n    import x\nexcept ImportError:\n    _seen = {}\ndef f(k):\n    _seen[k] = 1\n",
            {"process m.py:_seen"},
        ),
        ("class S:\n    seen = {}\ndef f(k):\n    S.seen[k] = 1\n", {"process m.py:S.seen"}),
        (
            "class A:\n    items = set()\n    def f(self, t):\n        self.items.add(t)\n"
            "        t.add_done_callback(self.items.discard)\n"
            "class B:\n    items = {}\n    def f(self, k):\n        self.items[k] = 1\n",
            {"process m.py:B.items"},
        ),
        ("_seen = {}\ndef f(k):\n    [_seen for _seen in range(2)]\n    _seen[k] = 1\n", {"process m.py:_seen"}),
        ("_seen = {}\ndef f(k):\n    def g(_seen):\n        pass\n    _seen[k] = 1\n", {"process m.py:_seen"}),
        (
            "_seen = {}\ndef f(k):\n    _seen = {}\n    def g():\n        global _seen\n        _seen[k] = 1\n",
            {"process m.py:_seen"},
        ),
        (
            "class S:\n    if True:\n        seen = {}\n    def f(self, k):\n        S.seen[k] = 1\n",
            {"process m.py:S.seen"},
        ),
        (
            "class S:\n    try:\n        with x():\n            seen = {}\n    finally:\n        pass\n"
            "    def f(self, k):\n        self.seen[k] = 1\n",
            {"process m.py:S.seen"},
        ),
        (
            "import asyncio\n_records = {}\ndef f(k):\n    _records[k] = (asyncio.Lock(), {'records': [k]})\n",
            {"process m.py:_records"},
        ),
        ("def f(redis, ns):\n    redis.set(f\"{ns or 'default'}:x\", 1)\n", {"redis ?m.py"}),
        ("ns = 'jobs'\ndef f(redis, ns):\n    redis.set(f'{ns}:x', 1)\n", {"redis ?m.py"}),
    ],
    ids=[
        "f-string-key",
        "constant-key",
        "key-builder",
        "thread-handoff",
        "unreadable-key",
        "orm-table",
        "core-table",
        "sql-table",
        "module-dict",
        "singleton-attribute",
        "helper-singleton",
        "class-attribute",
        "starred-family",
        "map-of-events",
        "registered-at-run-time",
        "filled-later-too",
        "class-built-at-import",
        "environment-default",
        "own-class-constant",
        "nested-function",
        "annotated-client",
        "reused-key-name",
        "dict-under-if",
        "dict-under-except",
        "class-store-written-outside",
        "another-class-task-set-name",
        "comprehension-target-does-not-shadow",
        "nested-parameter-does-not-shadow",
        "nested-global",
        "class-store-under-if",
        "class-store-under-try-with",
        "record-beside-a-lock",
        "runtime-or-default",
        "parameter-over-constant",
    ],
)
def test_known_positive(source: str, expected: set[str]) -> None:
    assert persisted_in(source, "m.py") == expected


@pytest.mark.parametrize(
    "source",
    [
        "def f(redis_client):\n    return redis_client.get('quota:user')\n",
        "def f(seen):\n    seen.set('a', 1)\n",
        "LOOKUP = {'a': 1}\ndef f(k):\n    return LOOKUP[k]\n",
        "def f(k):\n    local = {}\n    local[k] = 1\n",
        "_seen = {}\ndef f(k):\n    _seen = {}\n    _seen[k] = 1\n",
        "class T:\n    def __init__(self):\n        self.items = []\n    def f(self, x):\n        self.items.append(x)\n",
        '"""CREATE TABLE prose (id TEXT)."""\n',
        "_tasks = set()\ndef f(t):\n    _tasks.add(t)\n    t.add_done_callback(_tasks.discard)\n",
        "import asyncio\n_locks = {}\ndef f(k):\n    _locks.setdefault(k, asyncio.Lock())\n",
        "import asyncio\n_locks = {}\ndef f(k):\n    lock = _locks[k] = asyncio.Lock()\n",
        "_kinds = {}\ndef kind(cls):\n    _kinds[cls.name] = cls\n@kind\nclass A:\n    name = 'a'\n",
        "_hooks = []\ndef add(h):\n    _hooks.append(h)\nadd(1)\n",
        "_kinds = {}\ndef register_kind(name, cls: type[Base]):\n    _kinds[name] = cls\n",
        "def f(client: RedisSettings):\n    client.set('orders:new', 1)\n",
        "import asyncio, time\n_locks = {}\ndef f(k):\n    _locks[k] = (asyncio.Lock(), time.monotonic())\n",
        "_seen = {}\ndef f(k):\n    _seen = {}\n    def g():\n        _seen[k] = 1\n",
        "_seen = {}\ndef f(k):\n    [_seen.add(k) for _seen in k]\n",
    ],
    ids=[
        "redis-read",
        "not-redis",
        "constant-table",
        "per-call-dict",
        "shadowed-name",
        "per-instance",
        "docstring",
        "task-handles",
        "lock-map",
        "lock-map-by-name",
        "decorator-registry",
        "filled-at-import",
        "class-registry",
        "type-named-after-redis",
        "lock-with-its-age",
        "closure-over-a-local",
        "comprehension-own-target",
    ],
)
def test_known_negative(source: str) -> None:
    assert persisted_in(source, "m.py") == set()


def test_a_moved_line_keeps_the_key_and_a_declared_module_is_not_a_finding() -> None:
    source = "def f(redis):\n    redis.set('flag:on', 1)\n"
    assert persisted_in("\n\n" + source, "m.py") == persisted_in(source, "m.py")
    found = {concept: frozenset({"m.py"}) for concept in persisted_in(source, "m.py")}
    assert undeclared(found, set()) == {"redis flag:on"}
    assert undeclared(found, {"m.py"}) == set()


def test_a_new_module_writing_a_declared_key_family_is_a_finding() -> None:
    found = {"redis flag:on": frozenset({"declared.py", "new.py"})}
    assert undeclared(found, {"declared.py"}) == {"redis flag:on"}
