# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Chroma ``collection.get`` is never an unbounded whole-collection read (#23426).

An unbounded ``collection.get`` over a large collection materialises every matching row at once; hundreds of
thousands of rows with embeddings is multiple GB.  Every production read goes through the one pager
(``utils/chroma_paging.py``), which always passes ``limit=`` and ``offset=``; a point lookup by ``ids=`` is
bounded by the ids it names.  This guard sweeps the production Python of ``autobot-backend/`` and
``autobot_shared/`` for ``.get(...)`` calls whose receiver RESOLVES to a Chroma collection
(``repo_tests/_chroma_get_detect.py``) and fails any that carries neither ``limit=`` nor ``ids=``.

There is no allowlist: the sweep is clean because every such read is paged or bounded.
"""

from __future__ import annotations

from pathlib import Path

from repo_tests._chroma_get_detect import collection_gets, unbounded_gets
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = ("autobot-backend", "autobot-infrastructure", "autobot_shared")


def _is_test_path(rel: str) -> bool:
    base = rel.rsplit("/", 1)[-1]
    in_tests = any(part in rel.split("/") for part in ("tests", "testkit"))
    return is_test_filename(base, include_js=False) or "test_support" in base or in_tests


def _production_files(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *(f"{r}/*.py" for r in _ROOTS))
    except EmptyEnumeration:
        return []
    return [rel for rel in paths if not _is_test_path(rel)]


def _discover(root: Path) -> list[str]:
    """``path:line`` of every production ``get`` on a resolved Chroma collection, bounded or not."""
    sites: list[str] = []
    for rel in _production_files(root):
        text = (root / rel).read_text(encoding="utf-8")
        if ".get" in text:  # also `to_thread(col.get, ...)`: the call parenthesis does not follow `.get`
            sites.extend(f"{rel}:{line}" for line, _ in collection_gets(text))
    return sites


#: 34 resolved collection reads once the detector also sees ``to_thread(col.get, ...)`` offloads (#23426): the 27
#: keyword calls plus 7 offloaded point lookups and ``limit=`` reads (the 4 unbounded offloads it found are paged).
#: Growth leaves room for new ones.
GET_SITES = declare(
    "chroma-get-bounded-23426",
    discover=_discover,
    floor=34,
    growth=20,
    what="production Chroma collection .get call sites (path:line, #23426)",
)


def test_control_strings_are_detected():
    """The detector must flag each unbounded shape and pass the bounded ones."""
    flagged = [
        'col = client.get_collection("c")\ncol.get(where={"a": 1})',
        'col = await client.get_or_create_collection(name="c")\nawait col.get(include=["metadatas"])',
        'col = await asyncio.to_thread(client.create_collection, "c")\ncol.get(include=[])',
        "self._collection.get(include=['documents'])",
        "kb.vector_store._collection.get(include=['documents', 'metadatas'])",
        "def f(code_collection):\n    return code_collection.get(where=w, include=['metadatas'])",
        "def f(c: Collection):\n    return c.get(where=w)",
        'self._c = await client.get_collection("c")\nawait self._c.get(where=w)',
        "col = get_code_collection()\ncol.get(where=w, include=['metadatas'])",
        # aliases, loops and chains: one level of rebinding must not hide a read
        "c = kb.vector_store._collection\nc.get(where=w)",
        "def f(collection):\n    c2 = collection\n    return c2.get(include=['documents'])",
        "a = client.get_collection('a')\nb = client.get_collection('b')\nfor c in [a, b]:\n    c.get(where=w)",
        "self.store.coll = client.get_collection('c')\nself.store.coll.get(where=w)",
        "class A:\n    def __init__(self, client):\n        self.coll = client.get_collection('c')\n"
        "    def f(self):\n        return self.store.coll.get(where=w)",
        # a bare **kwargs proves no bound, and limit=None is no limit
        "def f(collection, **kw):\n    return collection.get(**kw)",
        "col = client.get_collection('c')\ncol.get(where=w, limit=None)",
        "col = client.get_collection('c')\ncol.get(where=w, limit=None, offset=0)",
        # a positional ``ids`` is the first argument of a collection ``get``: None is no bound
        "async def f(client):\n    col = await client.get_collection('c')\n    await col.get(None, where=w)",
        "def f(collection, *a):\n    return collection.get(*a, where=w)",
        # a local that is definitely None is no bound, constant or not
        "def f(collection):\n    n = None\n    return collection.get(where=w, limit=n)",
        "def f(collection):\n    n = None\n    n = None\n    return collection.get(where=w, ids=n)",
        "def f(collection):\n    n: int = None\n    return collection.get(where=w, limit=n)",
        # a read handed to an execution wrapper keeps its arguments' meaning
        "async def f(collection):\n    return await asyncio.to_thread(collection.get, where=w)",
        "async def f(collection):\n    return await to_thread(collection.get, include=['metadatas'], limit=None)",
        "async def f(collection, loop):\n    return await loop.run_in_executor(None, collection.get)",
        "def f(collection):\n    return functools.partial(collection.get, where=w)()",
        # a class body sees the None names around it
        "col = client.get_collection('c')\nLIMIT = None\nclass C:\n    rows = col.get(limit=LIMIT)",
    ]
    for source in flagged:
        assert unbounded_gets(source), source


def test_bounded_and_non_collection_reads_are_not_flagged():
    clean = [
        'col = client.get_collection("c")\ncol.get(ids=["a"])',
        'col = client.get_collection("c")\ncol.get(where=w, limit=10, offset=0)',
        "self._collection.get(include=[], limit=500)",
        "def f(collection):\n    return collection.get(ids=[i], include=['documents'])",
        "cache = {}\ncache.get('k')",
        "redis.get(key)",
        "def f(settings):\n    return settings.get(where=1)",
        "col = client.list_things()\ncol.get(where=w)",
        "c = client.list_things()\nd = c\nd.get(where=w)",
        "def f(collection, n):\n    c2 = collection\n    return c2.get(where=w, limit=n)",
        # a name with any other binding is trusted as a bound (a parameter, a second assignment, a loop)
        "def f(collection, n=None):\n    return collection.get(where=w, limit=n)",
        "def f(collection, m):\n    n = None\n    if m:\n        n = 5\n    return collection.get(where=w, limit=n)",
        "def f(collection):\n    n = 5\n    return collection.get(where=w, limit=n)",
        "def f(collection):\n    def n(): ...\n    n = None\n    return collection.get(where=w, limit=n)",
        "def f(collection):\n    class n: ...\n    n = None\n    return collection.get(where=w, limit=n)",
        "def f(collection, m):\n    n = None\n    match m:\n        case {**n}:\n            pass\n"
        "    return collection.get(where=w, limit=n)",
        "def f(collection):\n    n: int = None\n    n: int = 5\n    return collection.get(where=w, limit=n)",
        # a positional ``ids`` that is present is a point lookup; a paging helper supplies its own limit/offset
        "async def f(client, ids):\n    col = await client.get_collection('c')\n    await col.get(ids, where=w)",
        "async def f(collection):\n    return await gather_pages(collection.get, where=w)",
        "async def f(collection):\n    return await asyncio.to_thread(collection.get, where=w, limit=50, offset=0)",
        "async def f(collection, ids):\n    return await asyncio.to_thread(collection.get, ids=ids)",
        "async def f(collection):\n    return await asyncio.to_thread(redis.get, key)",
        "def f(collection, **kw):\n    return collection.get(ids=['a'], **kw)",
        "other.coll.get(where=w)",
        "col = client.get_collection('c')\nLIMIT = None\nclass C:\n    LIMIT = 5\n    rows = col.get(limit=LIMIT)",
        "class A:\n    def __init__(self, client):\n        self.X = client.get_collection('c')\n"
        "    def f(self, other):\n        return other.X.get(where=w)",
    ]
    for source in clean:
        assert unbounded_gets(source) == [], source


def test_the_sweep_reaches_the_known_reads():
    """Vacuity floor: an empty scan (wrong root, wrong suffix) must not pass as a clean tree."""
    GET_SITES.examined(_ROOT)


def test_every_production_collection_get_is_paged_or_bounded():
    offenders: list[str] = []
    checked = 0
    for rel in sorted({site.rsplit(":", 1)[0] for site in GET_SITES.examined(_ROOT)}):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        checked += len(collection_gets(text))
        offenders += [f"{rel}:{line}" for line in unbounded_gets(text)]
    GET_SITES.completed(checked)
    assert not offenders, "a collection read without limit= or ids= loads the whole collection (#23426):\n  " + (
        "\n  ".join(offenders)
    )
