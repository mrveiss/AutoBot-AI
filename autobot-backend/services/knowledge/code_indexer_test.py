# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for CodeIndexer (#4820)."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

tree_sitter_available = True
try:
    import tree_sitter_python  # noqa: F401
except ImportError:
    tree_sitter_available = False

requires_tree_sitter = pytest.mark.skipif(not tree_sitter_available, reason="tree-sitter-python not installed")

from services.knowledge.code_graph_records import find_callers
from services.knowledge.code_indexer import (
    CodeIndexer,
    _make_node_id,
    extract_python,
)

SOURCE = "src-a"


def _n(path_id: str, source_id: str = SOURCE) -> str:
    """The persisted node id of a module-path id: ``<source>:<module path>`` (#21010)."""
    return f"{source_id}:{path_id}"


SIMPLE_PYTHON = b"""
def greet(name: str) -> str:
    return "hello " + name

class Greeter:
    def run(self) -> None:
        greet("world")
"""


def _write_sources(root: Path, files: dict[str, bytes]) -> None:
    """Write a fixture tree under root. Sync on purpose: async tests run it
    through asyncio.to_thread, so the writes stay off the event loop."""
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def _all_upserted(indexer: CodeIndexer) -> list[tuple[str, dict]]:
    """Flatten every (id, metadata) pair upserted on a MagicMock collection."""
    pairs: list[tuple[str, dict]] = []
    for call_args in indexer._collection.upsert.call_args_list:
        pairs.extend(zip(call_args[1]["ids"], call_args[1]["metadatas"]))
    return pairs


def _find_edge(indexer: CodeIndexer, caller_id: str, target_name: str) -> dict | None:
    for _nid, meta in _all_upserted(indexer):
        is_match = meta.get("caller_id") == caller_id and meta.get("target_name") == target_name
        if meta.get("record_type") == "edge" and is_match:
            return meta
    return None


def test_make_node_id_is_stable_and_dotted() -> None:
    """#13470: the canonical identity is the dotted module-path scheme, not the
    old lowercase '<stem>::<name>' one — that scheme collided whenever two
    files shared a basename (see autobot_shared/code_graph/identity_test.py)."""
    nid = _make_node_id("MyFunc", "src.auth")
    assert nid == "src.auth.MyFunc"
    assert nid == _make_node_id("MyFunc", "src.auth")


@requires_tree_sitter
def test_extract_python_finds_function_nodes() -> None:
    result = extract_python("module.py", SIMPLE_PYTHON, SOURCE)
    node_names = [n["name"] for n in result["nodes"]]
    assert "greet" in node_names


@requires_tree_sitter
def test_extract_python_finds_class_nodes() -> None:
    result = extract_python("module.py", SIMPLE_PYTHON, SOURCE)
    node_names = [n["name"] for n in result["nodes"]]
    assert "Greeter" in node_names


@requires_tree_sitter
def test_extract_python_finds_call_edge() -> None:
    result = extract_python("module.py", SIMPLE_PYTHON, SOURCE)
    edge_pairs = [(e["source"], e["target_name"]) for e in result["edges"]]
    assert any(target == "greet" for _, target in edge_pairs)


@requires_tree_sitter
def test_extract_python_no_duplicate_edges() -> None:
    result = extract_python("module.py", SIMPLE_PYTHON, SOURCE)
    pairs = [(e["source"], e["target_name"]) for e in result["edges"]]
    assert len(pairs) == len(set(pairs))


def _make_indexer(tmp_path: Path):
    collection = MagicMock()
    collection.upsert = MagicMock()
    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(return_value=[0.1] * 384)
    cache_file = tmp_path / ".code_index_hashes.json"
    return CodeIndexer(collection=collection, embed_model=embed_model, source_id=SOURCE, cache_file=cache_file)


@requires_tree_sitter
async def test_index_python_file_upserts_nodes(tmp_path) -> None:
    src = tmp_path / "module.py"
    await asyncio.to_thread(src.write_bytes, SIMPLE_PYTHON)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_file(str(src), root_dir=str(tmp_path))
    assert result.success > 0
    assert indexer._collection.upsert.called


@requires_tree_sitter
async def test_index_unchanged_file_skips(tmp_path) -> None:
    src = tmp_path / "module.py"
    await asyncio.to_thread(src.write_bytes, SIMPLE_PYTHON)
    indexer = _make_indexer(tmp_path)
    await indexer.index_file(str(src), root_dir=str(tmp_path))
    call_count_first = indexer._collection.upsert.call_count

    result = await indexer.index_file(str(src), root_dir=str(tmp_path))
    assert result.skipped == 1
    assert indexer._collection.upsert.call_count == call_count_first


@requires_tree_sitter
async def test_force_reindex_bypasses_cache(tmp_path) -> None:
    src = tmp_path / "module.py"
    await asyncio.to_thread(src.write_bytes, SIMPLE_PYTHON)
    indexer = _make_indexer(tmp_path)
    await indexer.index_file(str(src), root_dir=str(tmp_path))
    call_count_first = indexer._collection.upsert.call_count

    result = await indexer.index_file(str(src), root_dir=str(tmp_path), force=True)
    assert result.success > 0
    assert indexer._collection.upsert.call_count > call_count_first


# ---------------------------------------------------------------------------
# index_directory — wiring tests (#4835)
# ---------------------------------------------------------------------------


@requires_tree_sitter
@pytest.mark.asyncio
async def test_index_directory_indexes_all_py_files(tmp_path) -> None:
    """index_directory walks a tree and indexes every .py file."""
    # README.md should be skipped
    files = {"a.py": SIMPLE_PYTHON, "b.py": b"def foo(): pass\n", "README.md": b"# readme"}
    await asyncio.to_thread(_write_sources, tmp_path, files)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_directory(str(tmp_path))
    # At least the nodes from a.py and b.py must be indexed
    assert result.success > 0
    assert result.failed == 0


@requires_tree_sitter
@pytest.mark.asyncio
async def test_index_directory_skips_hidden_dirs(tmp_path) -> None:
    """index_directory skips files inside .git and similar hidden directories."""
    files = {".git/hook.py": b"def x(): pass\n", "real.py": SIMPLE_PYTHON}
    await asyncio.to_thread(_write_sources, tmp_path, files)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_directory(str(tmp_path))
    # Only real.py nodes should be indexed; hidden dir is skipped
    assert result.success > 0
    # Verify hidden file was not touched
    upserted_ids = [call_args[1]["ids"][0] for call_args in indexer._collection.upsert.call_args_list]
    assert not any("hook" in nid for nid in upserted_ids)


@requires_tree_sitter
@pytest.mark.asyncio
async def test_index_directory_skips_node_modules(tmp_path) -> None:
    """index_directory skips node_modules entirely."""
    files = {"node_modules/pkg/index.js": b"function x(){}", "app.py": SIMPLE_PYTHON}
    await asyncio.to_thread(_write_sources, tmp_path, files)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_directory(str(tmp_path))
    assert result.success > 0
    upserted_ids = [call_args[1]["ids"][0] for call_args in indexer._collection.upsert.call_args_list]
    assert not any("index" in nid and "node_modules" in str(nid) for nid in upserted_ids)


@pytest.mark.asyncio
async def test_index_directory_unsupported_extension_skipped(tmp_path) -> None:
    """index_directory skips files with unsupported extensions."""
    await asyncio.to_thread(_write_sources, tmp_path, {"config.yaml": b"key: value\n"})
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_directory(str(tmp_path))
    assert result.success == 0
    assert result.skipped == 0  # skipped only counts supported-but-hash-match; unsupported = 0

    # #13508: a completed run always writes one provenance record, so "nothing was
    # upserted" is no longer the right question — "no graph content was upserted"
    # is. Asserted by record_type rather than by call count, which keeps the
    # original intent and stops a future extra bookkeeping record breaking it again.
    content_records = [
        metadata
        for call in indexer._collection.upsert.call_args_list
        for metadata in (call.kwargs.get("metadatas") or [])
        if metadata.get("record_type") != "graph_provenance"
    ]
    assert content_records == []


# ---------------------------------------------------------------------------
# Concurrent index_directory — hash cache write-race regression (#4895)
# ---------------------------------------------------------------------------


def _fresh_cache_file(tmp_path: Path) -> Path:
    """Shared cache path with any stale process-level lock for it cleared."""
    import services.knowledge.code_indexer as _ci_mod

    cache_file = tmp_path / ".code_index_hashes.json"
    _ci_mod._CACHE_FILE_LOCKS.pop(str(cache_file), None)
    return cache_file


def _make_cache_sharing_indexer(cache_file: Path) -> CodeIndexer:
    return CodeIndexer(
        collection=MagicMock(upsert=MagicMock()),
        embed_model=MagicMock(get_text_embedding=MagicMock(return_value=[0.1] * 384)),
        source_id=SOURCE,
        cache_file=cache_file,
    )


@requires_tree_sitter
@pytest.mark.asyncio
async def test_concurrent_index_directory_preserves_all_cache_entries(tmp_path) -> None:
    """Two concurrent index_directory() calls on disjoint file sets must both
    have their cache entries persisted — neither must overwrite the other."""
    import json as _json

    # Two source directories, each with one .py file
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    files = {"dir_a/alpha.py": b"def alpha(): pass\n", "dir_b/beta.py": b"def beta(): pass\n"}
    await asyncio.to_thread(_write_sources, tmp_path, files)

    # Both indexers share the same cache file (mirrors production behaviour).
    cache_file = _fresh_cache_file(tmp_path)

    indexer_a = _make_cache_sharing_indexer(cache_file)
    indexer_b = _make_cache_sharing_indexer(cache_file)

    # Run both concurrently — the lock must serialise the load+index+save cycle.
    await asyncio.gather(
        indexer_a.index_directory(str(dir_a)),
        indexer_b.index_directory(str(dir_b)),
    )

    cache = _json.loads(await asyncio.to_thread(cache_file.read_text, encoding="utf-8"))
    # Both files must appear in the final cache.
    assert any("alpha" in k for k in cache), f"alpha.py missing from cache: {cache}"
    assert any("beta" in k for k in cache), f"beta.py missing from cache: {cache}"


# ---------------------------------------------------------------------------
# index_code endpoint — takes a registered source, never a caller-chosen directory (#21010, #4894)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"source_id": ""},
        {"source_id": "*"},
        {"source_id": "../etc"},
        {"root_dir": "/etc"},
        {"source_id": 123},  # a non-string used to raise TypeError in the regex: a 500, not a 422 (#22435)
        {"source_id": ["src-a"]},
        {"source_id": True},
    ],
)
async def test_index_code_refuses_a_missing_or_malformed_source(body) -> None:
    """No source, or one that could reach another namespace, is a 422 before anything is queued."""
    from unittest.mock import AsyncMock, patch

    from fastapi import HTTPException

    from api.knowledge_population import index_code

    with patch("auth_middleware.get_current_user", AsyncMock(return_value={"username": "admin"})):
        with pytest.raises(HTTPException) as exc_info:
            await index_code(body, {"username": "admin"})
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_index_code_refuses_a_source_the_caller_may_not_use() -> None:
    """The source is authorised like every analytics route's: an unknown or private one is a 404."""
    from unittest.mock import AsyncMock, patch

    from fastapi import HTTPException

    from api.knowledge_population import index_code

    denied = HTTPException(status_code=404, detail="Code source not found")
    with (
        patch("auth_middleware.get_current_user", AsyncMock(return_value={"username": "admin"})),
        patch("api.codebase_analytics.endpoints.shared.authorize_source_access", AsyncMock(side_effect=denied)),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await index_code({"source_id": "src-private"}, {"username": "admin"})
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_index_code_indexes_the_sources_own_checkout_stamped_with_its_id(tmp_path) -> None:
    """The directory is the source's checkout and the source id travels to the indexer."""
    from unittest.mock import AsyncMock, patch

    from api.knowledge_population import index_code

    checkout = tmp_path / "checkout"
    await asyncio.to_thread(checkout.mkdir)
    started = MagicMock()
    with (
        patch("auth_middleware.get_current_user", AsyncMock(return_value={"username": "admin"})),
        patch("api.codebase_analytics.endpoints.shared.authorize_source_access", AsyncMock()),
        patch("api.codebase_analytics.endpoints.shared.resolve_scan_root", AsyncMock(return_value=checkout)),
        patch("services.knowledge.task_status_manager.TaskStatusManager.create_task", AsyncMock()),
        # a free claim (None = won): with Redis enabled and no client the gate refuses by design (#22435)
        patch("api.codebase_analytics.index_dedup.claim_run", AsyncMock(return_value=None)),
        patch("api.knowledge_code_indexing.start_code_indexing", started),
    ):
        response = await index_code({"source_id": "src-a", "force": True}, {"username": "admin"})

    assert response["status"] == "queued" and response["task_id"]
    started.assert_called_once_with(response["task_id"], "src-a", str(checkout), True, "route")


@requires_tree_sitter
@pytest.mark.asyncio
async def test_class_method_call_graph(tmp_path) -> None:
    """Class method node id includes the class (#4908); its outgoing call is
    persisted as a resolved edge document pointing at the sibling method (#13469).

    Regression test for a pre-existing bug this PR fixes as a side effect of
    the resolver rework: the call-graph pass never tracked class scope, so a
    method's structural-pass id and its own call-graph scope disagreed and
    its calls never attached to it at all — this test failed on
    origin/main before this PR (`run`'s calls metadata was `''`, see
    the PR description for the captured before/after run)."""
    source = b"""
class MyClass:
    def helper(self) -> None:
        pass

    def run(self) -> None:
        self.helper()
"""
    src = tmp_path / "mymod.py"
    await asyncio.to_thread(src.write_bytes, source)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_file(str(src), root_dir=str(tmp_path))
    assert result.success > 0

    upserted_ids = [nid for nid, _meta in _all_upserted(indexer)]
    assert _n("mymod.MyClass.run") in upserted_ids, f"Expected 'mymod.MyClass.run' in upserted IDs, got: {upserted_ids}"
    assert _n("mymod.MyClass.helper") in upserted_ids

    edge = _find_edge(indexer, caller_id=_n("mymod.MyClass.run"), target_name="helper")
    assert edge is not None, f"Expected an edge run->helper, got ids: {upserted_ids}"
    assert edge["target_id"] == _n("mymod.MyClass.helper")
    assert edge["origin"] == "extracted"
    assert edge["resolved"] is True


# ---------------------------------------------------------------------------
# dep_error propagation — missing tree-sitter counted as failed (#4938)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_index_file_dep_error_counts_as_failed(tmp_path) -> None:
    """When an extractor returns dep_error, index_file must record failed=1 not skipped=1."""
    import services.knowledge.code_indexer as _ci_mod

    src = tmp_path / "module.py"
    await asyncio.to_thread(src.write_bytes, SIMPLE_PYTHON)
    indexer = _make_indexer(tmp_path)

    dep_error_result = {"nodes": [], "edges": [], "dep_error": "tree-sitter-python not installed"}
    original = _ci_mod._EXTRACTORS[".py"]
    try:
        _ci_mod._EXTRACTORS[".py"] = lambda path, content, source_id: dep_error_result
        result = await indexer.index_file(str(src), root_dir=str(tmp_path))
    finally:
        _ci_mod._EXTRACTORS[".py"] = original

    assert result.failed == 1
    assert result.skipped == 0
    assert result.success == 0
    assert any("missing dependency" in e for e in result.errors)
    assert any("tree-sitter-python" in e for e in result.errors)


# ---------------------------------------------------------------------------
# Honest provenance — ambiguous and unresolved callees (#13469, #13482 Q2)
# ---------------------------------------------------------------------------


@requires_tree_sitter
@pytest.mark.asyncio
async def test_ambiguous_and_unresolved_calls_recorded_honestly(tmp_path) -> None:
    """A callee matching two candidates is "ambiguous", not silently dropped
    or mislabelled "extracted"; a callee matching none is "inferred" with
    target_id="" and resolved=False, never invented."""
    files = {
        "a_one.py": b"def process() -> None:\n    pass\n",
        "a_two.py": b"def process() -> None:\n    pass\n",
        "b_caller.py": b"def caller() -> None:\n    process()\n    totally_unknown_function()\n",
    }
    await asyncio.to_thread(_write_sources, tmp_path, files)
    indexer = _make_indexer(tmp_path)
    result = await indexer.index_directory(str(tmp_path))
    assert result.failed == 0

    ambiguous = _find_edge(indexer, caller_id=_n("b_caller.caller"), target_name="process")
    assert ambiguous is not None
    assert ambiguous["origin"] == "ambiguous"
    assert ambiguous["target_id"] == ""
    assert ambiguous["resolved"] is False
    assert ambiguous["candidate_count"] == 2

    unresolved = _find_edge(indexer, caller_id=_n("b_caller.caller"), target_name="totally_unknown_function")
    assert unresolved is not None
    assert unresolved["origin"] == "inferred"
    assert unresolved["target_id"] == ""
    assert unresolved["resolved"] is False
    assert unresolved["candidate_count"] == 0


# ---------------------------------------------------------------------------
# Traversal — "who calls X" (#13469; the umbrella #13467 says this capability
# does not exist today because the old `calls` CSV had no readers)
# ---------------------------------------------------------------------------


class _FakeCollection:
    """Minimal in-memory ChromaDB-collection stand-in with *real* upsert/get(where=)
    semantics, supporting exactly the query shapes this module issues
    (plain equality and ``$and``/``$eq``).

    ``autobot-backend/conftest.py`` stubs the real ``chromadb`` package for
    this entire test suite with a MagicMock (#MVA-1119 — the real client
    hangs at import time without a local Chroma server), so a test wanting
    real query *behaviour* rather than a mock that only records calls needs
    its own minimal implementation. This is not a duplicate ChromaDB client —
    it implements only the two operations CodeIndexer/find_callers use.
    """

    def __init__(self) -> None:
        self._records: dict[str, dict] = {}

    def upsert(self, ids: list[str], embeddings: list, documents: list[str], metadatas: list[dict]) -> None:
        for nid, meta in zip(ids, metadatas):
            self._records[nid] = meta

    def update(self, ids, metadatas, documents=None) -> None:
        """ChromaDB's update: rewrites ids already stored and silently drops unknown ones (#22985 late pass)."""
        self._records.update({i: m for i, m in zip(ids, metadatas) if i in self._records})

    def delete(self, ids) -> None:
        """ChromaDB's delete by id: the prune of records a re-index no longer produces (#23514)."""
        for rid in ids:
            self._records.pop(rid, None)

    def get(
        self, where: dict | None = None, include: list[str] | None = None, limit: int | None = None, offset: int = 0
    ) -> dict:
        """Paged ``get`` (#23426): refuses a ``where`` read without ``limit``, slices by ``offset``/``limit``."""
        assert limit is not None, "unbounded collection.get"
        matched = [(nid, meta) for nid, meta in self._records.items() if _fake_where_matches(meta, where)]
        matched = matched[offset : offset + limit]
        return {"ids": [nid for nid, _ in matched], "metadatas": [meta for _, meta in matched]}


def _fake_where_matches(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_fake_where_matches(meta, clause) for clause in where["$and"])
    return all(meta.get(key) == (val["$eq"] if isinstance(val, dict) else val) for key, val in where.items())


def _make_fake_indexer(collection: "_FakeCollection", tmp_path: Path) -> CodeIndexer:
    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(side_effect=lambda text: [float(len(text) % 7)] * 4)
    return CodeIndexer(
        collection=collection, embed_model=embed_model, source_id=SOURCE, cache_file=tmp_path / ".cache.json"
    )


@requires_tree_sitter
@pytest.mark.asyncio
async def test_find_callers_traversal(tmp_path) -> None:
    """Given an indexed fixture repo, find_callers() answers "who calls helper"
    with an exact metadata lookup against the persisted edge documents — the
    traversal capability #13467 says does not exist today because the old
    `calls` CSV field had no readers."""
    collection = _FakeCollection()
    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(side_effect=lambda text: [float(len(text) % 7)] * 4)
    indexer = CodeIndexer(
        collection=collection, embed_model=embed_model, source_id=SOURCE, cache_file=tmp_path / ".cache.json"
    )

    files = {
        "helpers.py": b"def helper() -> None:\n    pass\n",
        "service_a.py": b"def run_a() -> None:\n    helper()\n",
        "service_b.py": b"def run_b() -> None:\n    helper()\n",
        "service_c.py": b"def run_c() -> None:\n    pass\n",
    }
    await asyncio.to_thread(_write_sources, tmp_path, files)

    result = await indexer.index_directory(str(tmp_path))
    assert result.failed == 0

    callers = await find_callers(collection, target_id=_n("helpers.helper"), source_id=SOURCE)
    caller_ids = {edge["caller_id"] for edge in callers}
    assert caller_ids == {_n("service_a.run_a"), _n("service_b.run_b")}
    assert all(edge["origin"] in ("extracted", "inferred") for edge in callers)


@requires_tree_sitter
@pytest.mark.asyncio
async def test_known_ids_seeded_across_reindex_runs(tmp_path) -> None:
    """A second index_directory() run (simulating a later incremental reindex)
    still resolves a cross-file call even though the callee's file is
    unchanged and therefore skipped by the hash cache (#13469) — without
    seeding known ids from the collection, this would regress to "unresolved"
    every run after the first."""
    collection = _FakeCollection()
    files = {
        "helpers.py": b"def helper() -> None:\n    pass\n",
        "service_a.py": b"def run_a() -> None:\n    helper()\n",
    }
    await asyncio.to_thread(_write_sources, tmp_path, files)

    first_indexer = _make_fake_indexer(collection, tmp_path)
    await first_indexer.index_directory(str(tmp_path))

    # New file added; helpers.py/service_a.py are unchanged and will be
    # skipped by the hash cache on this second, independent CodeIndexer run.
    await asyncio.to_thread(_write_sources, tmp_path, {"service_c.py": b"def run_c() -> None:\n    helper()\n"})
    second_indexer = _make_fake_indexer(collection, tmp_path)
    result = await second_indexer.index_directory(str(tmp_path))
    assert result.failed == 0

    callers = await find_callers(collection, target_id=_n("helpers.helper"), source_id=SOURCE)
    caller_ids = {edge["caller_id"] for edge in callers}
    assert _n("service_c.run_c") in caller_ids


@pytest.mark.parametrize(
    ("content", "reason"),
    [(None, "missing"), ("directory", "unreadable"), (b"{not json", "malformed"), (b"[1]", "malformed")],
)
def test_a_discarded_hash_cache_is_logged_with_source_and_reason(tmp_path, content, reason) -> None:
    """#23514 AC3: the next run embeds every file, so the log has to say why."""
    cache_file = tmp_path / "cache.json"
    if content == "directory":
        cache_file.mkdir()  # exists, and reading it raises OSError
    elif content is not None:
        cache_file.write_bytes(content)

    with patch("services.knowledge.code_indexer.logger") as log:
        indexer = CodeIndexer(collection=MagicMock(), embed_model=MagicMock(), source_id=SOURCE, cache_file=cache_file)

    assert indexer._hash_cache == {}
    log.warning.assert_called_once()
    assert log.warning.call_args.args[1:] == (reason, SOURCE)
