# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AST-based code indexer using tree-sitter (#4820).

Two-pass extraction per source file:
  Pass 1 (structural): walk AST for function/class declarations -> nodes.
  Pass 2 (call-graph): walk function bodies for call expressions -> edges.

Results are embedded and upserted into ChromaDB following the same
SHA-256 content-hash cache + upsert pattern as DocIndexer.

Issue #13469: edges used to be flattened into a comma-joined string of raw
callee names on the node's own metadata (a "calls" field with zero readers)
and stamped "extracted" unconditionally. They are now resolved against the
canonical identity/resolver in autobot_shared/code_graph/ (#13470) and
persisted as their own documents in the same collection
(``metadata["record_type"] == "edge"``), each carrying the target node id
(when resolved), the raw target name (always), and one of the three
provenance tiers (#13482 Q2) so "who calls X" is an exact metadata lookup
instead of a string nobody could parse back into a graph.

Supported languages: Python, JavaScript/TypeScript.
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from api.source_scope import require_source_id
from autobot_shared.code_graph import ResolvedCall, SuffixIndexedIds, compute_node_id, resolve_call
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_call_sites import add_call_site
from services.knowledge.code_graph_embeddings import edges_to_write, embedding_model_name, plan_node_vectors
from services.knowledge.code_graph_late_edges import blocked_by_failed_targets, re_resolve_late_edges
from services.knowledge.code_graph_provenance import (  # noqa: F401  (re-exported: existing importers use this module)
    _PROVENANCE_RECORD_TYPE,
    GraphProvenance,
    _git_head_commit,
    _log_provenance,
    graph_commits_behind,
    load_graph_provenance,
    provenance_id,
)
from services.knowledge.code_graph_prune import GraphPruner
from services.knowledge.code_graph_records import (
    WriteFenced,
    _build_edge_batch,
    _build_edge_metadata,
    _node_document,
    _node_metadata,
    call_collection,
    drained,
    edge_id,
)
from services.knowledge.code_graph_refresh import refresh_write_args
from services.knowledge.code_graph_scope import NODE_NAMESPACE_SEP, graph_where, scoped_module_path
from services.knowledge.code_index_cache import CACHE_VERSION_KEY as _CACHE_VERSION_KEY  # noqa: F401  (re-exported)
from services.knowledge.code_index_cache import SIGNATURE_KEY_PREFIX as _SIGNATURE_KEY_PREFIX
from services.knowledge.code_index_cache import (
    SavePacer,
    finish_reembedding,
    forget_emptied_source,
    is_reembedding,
    load_hash_cache,
    mark_embedding_model,
    recorded_model,
    save_hash_cache,
)
from services.knowledge.code_index_result import CodeIndexResult, fold_file_result, record_unsupported_code
from services.knowledge.code_index_versioning import (  # noqa: F401  (EXTRACTOR_VERSION re-exported)
    EXTRACTOR_VERSION,
    cache_version,
    grammar_versions_json,
    installed_grammar_versions,
)
from services.knowledge.index_cache_paths import code_index_hashes
from utils.chroma_paging import METADATA_PAGE_SIZE as PAGE
from utils.chroma_paging import collect_ids_with, count_ids, fold_pages, tally_flagged
from utils.file_categorization import (
    ALL_CODE_EXTENSIONS,
    JS_EXTENSIONS,
    PYTHON_EXTENSIONS,
    TS_EXTENSIONS,
    VUE_EXTENSIONS,
    is_skipped_path,
)

logger = get_logger(__name__)

# Process-level locks keyed by cache file path.  Two concurrent index_directory()
# calls that share the same cache file (same CodeIndexer instance or different
# instances pointing at the same path) will serialize through this lock so that
# neither loses the other's cache entries. Other worker processes are excluded by the save itself (code_index_cache).
_CACHE_FILE_LOCKS: dict[str, asyncio.Lock] = {}


def _get_cache_lock(path: str) -> asyncio.Lock:
    """Return (creating if necessary) the asyncio.Lock for *path*."""
    if path not in _CACHE_FILE_LOCKS:
        _CACHE_FILE_LOCKS[path] = asyncio.Lock()
    return _CACHE_FILE_LOCKS[path]


def _make_node_id(name: str, module_path: str, parent_class: str | None = None) -> str:
    """Node id via the canonical autobot_shared.code_graph scheme (#13470).

    Thin wrapper kept so callers in this module read the same as before;
    ``compute_node_id`` is the single implementation shared with
    ``api/codebase_analytics/endpoints/call_graph.py``.
    """
    return compute_node_id(name, module_path, parent_class)


def extract_python(source_path: str, content: bytes, source_id: str) -> dict:
    """Two-pass tree-sitter extraction for Python.

    *source_path* must be project-relative (e.g. ``"services/knowledge/code_indexer.py"``);
    it is used to derive the module path both passes key nodes/edges on, namespaced by the
    registry *source_id* (#21010).

    Returns {"nodes": [...], "edges": [...]}.
    """
    try:
        import tree_sitter_python as tspython
        from tree_sitter import Language, Parser
    except ImportError as exc:
        logger.error("tree-sitter-python not installed — AST indexing disabled: %s", exc)
        return {"nodes": [], "edges": [], "dep_error": str(exc)}

    lang = Language(tspython.language())
    parser = Parser(lang)
    tree = parser.parse(content)

    module_path = scoped_module_path(source_id, source_path)
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    seen_edges: dict[tuple[str, str], dict] = {}

    _py_structural(tree.root_node, module_path, source_path, nodes, current_class=None)
    _py_call_graph(tree.root_node, module_path, source_path, edges, seen_edges, current_scope=None, current_class=None)

    return {"nodes": list(nodes.values()), "edges": edges}


def _store_node(
    node: Any, name: str, module_path: str, source_path: str, nodes: dict, kind: str, current_class: str | None
) -> None:
    """Record one structural node. Shared by the Python and JS/TS structural passes."""
    nid = _make_node_id(name, module_path, current_class)
    nodes[nid] = {
        "id": nid,
        "name": name,
        "kind": kind,
        "source_path": source_path,
        "line": node.start_point[0] + 1,
        "parent": _make_node_id(current_class, module_path) if current_class else None,
    }


def _record_call_edge(
    node: Any,
    module_path: str,
    source_path: str,
    current_scope: str,
    current_class: str | None,
    edges: list,
    seen: dict,
) -> None:
    """Record one raw call edge (target not yet resolved). Shared by Python and JS/TS."""
    func_node = node.child_by_field_name("function")
    if not func_node:
        return
    raw = func_node.text.decode("utf-8").split("(")[0]
    target_name = raw.split(".")[-1]
    line = node.start_point[0] + 1  # call site, not the callee's def line (#13471)
    edge = seen.get((current_scope, target_name))
    if edge is not None:
        add_call_site(edge, line)  # #21317: one edge per (scope, target), every call-site line
        return
    edge = _new_call_edge(current_scope, target_name, module_path, source_path, current_class, line)
    seen[(current_scope, target_name)] = edge
    edges.append(edge)


def _new_call_edge(
    scope: str, target: str, module_path: str, source_path: str, current_class: str | None, line: int
) -> dict:
    """The extracted (not yet resolved) call edge, carrying its first call site."""
    return {
        "source": scope,
        "target_name": target,
        "module_path": module_path,
        "current_class": current_class,
        "kind": "calls",
        "source_path": source_path,
        "lines": [line],
        "dropped_call_sites": 0,
    }


def _py_structural(node: Any, module_path: str, source_path: str, nodes: dict, current_class: str | None) -> None:
    """Structural pass: record function/class nodes, tracking class scope (#13469).

    Fixes a pre-existing bug where class scope was tracked here but not by
    ``_py_call_graph`` (below), so a method's node id and its call-graph
    scope disagreed and its outgoing calls never attached to it — see
    ``test_class_method_call_graph``, which failed on this before #13469.
    """
    if node.type == "function_definition":
        name_node = node.child_by_field_name("name")
        if name_node:
            name = name_node.text.decode("utf-8")
            _store_node(node, name, module_path, source_path, nodes, "function", current_class)
            for child in node.children:
                _py_structural(child, module_path, source_path, nodes, current_class)
            return
    if node.type == "class_definition":
        name_node = node.child_by_field_name("name")
        if name_node:
            class_name = name_node.text.decode("utf-8")
            _store_node(node, class_name, module_path, source_path, nodes, "class", current_class)
            for child in node.children:
                _py_structural(child, module_path, source_path, nodes, class_name)
            return
    for child in node.children:
        _py_structural(child, module_path, source_path, nodes, current_class)


def _py_call_graph(
    node: Any,
    module_path: str,
    source_path: str,
    edges: list,
    seen: dict,
    current_scope: str | None,
    current_class: str | None,
) -> None:
    """Call-graph pass: record raw call edges, now tracking class scope (#13469;
    see the docstring on ``_py_structural`` for the bug this fixes)."""
    if node.type == "function_definition":
        name_node = node.child_by_field_name("name")
        scope = (
            _make_node_id(name_node.text.decode("utf-8"), module_path, current_class) if name_node else current_scope
        )
        for child in node.children:
            _py_call_graph(child, module_path, source_path, edges, seen, scope, current_class)
        return
    if node.type == "class_definition":
        name_node = node.child_by_field_name("name")
        class_name = name_node.text.decode("utf-8") if name_node else current_class
        for child in node.children:
            _py_call_graph(child, module_path, source_path, edges, seen, current_scope, class_name)
        return
    if node.type == "call" and current_scope:
        _record_call_edge(node, module_path, source_path, current_scope, current_class, edges, seen)
    for child in node.children:
        _py_call_graph(child, module_path, source_path, edges, seen, current_scope, current_class)


def _js_structural(node: Any, module_path: str, source_path: str, nodes: dict, current_class: str | None) -> None:
    """Structural pass for JS/TS/Vue. Fixes the same class-scope bug as ``_py_structural``:
    the original never updated ``parent_scope`` when descending into a ``class_declaration``,
    so JS/TS methods never nested under their class."""
    if node.type in ("function_declaration", "arrow_function", "function_expression"):
        name_node = node.child_by_field_name("name")
        name = name_node.text.decode("utf-8") if name_node else f"anon_{node.start_point[0]}"
        _store_node(node, name, module_path, source_path, nodes, "function", current_class)
        for child in node.children:
            _js_structural(child, module_path, source_path, nodes, current_class)
        return
    if node.type == "class_declaration":
        name_node = node.child_by_field_name("name")
        if name_node:
            class_name = name_node.text.decode("utf-8")
            _store_node(node, class_name, module_path, source_path, nodes, "class", current_class)
            for child in node.children:
                _js_structural(child, module_path, source_path, nodes, class_name)
            return
    for child in node.children:
        _js_structural(child, module_path, source_path, nodes, current_class)


def _js_call_graph(
    node: Any,
    module_path: str,
    source_path: str,
    edges: list,
    seen: dict,
    current_scope: str | None,
    current_class: str | None,
) -> None:
    """Call-graph pass for JS/TS/Vue; mirrors ``_py_call_graph``."""
    if node.type in ("function_declaration", "arrow_function", "function_expression"):
        name_node = node.child_by_field_name("name")
        scope = (
            _make_node_id(name_node.text.decode("utf-8"), module_path, current_class) if name_node else current_scope
        )
        for child in node.children:
            _js_call_graph(child, module_path, source_path, edges, seen, scope, current_class)
        return
    if node.type == "class_declaration":
        name_node = node.child_by_field_name("name")
        class_name = name_node.text.decode("utf-8") if name_node else current_class
        for child in node.children:
            _js_call_graph(child, module_path, source_path, edges, seen, current_scope, class_name)
        return
    if node.type == "call_expression" and current_scope:
        _record_call_edge(node, module_path, source_path, current_scope, current_class, edges, seen)
    for child in node.children:
        _js_call_graph(child, module_path, source_path, edges, seen, current_scope, current_class)


def extract_javascript(source_path: str, content: bytes, source_id: str) -> dict:
    """Two-pass extraction for JavaScript/TypeScript. *source_path* must be project-relative."""
    try:
        import tree_sitter_javascript as tsjs
        from tree_sitter import Language, Parser
    except ImportError as exc:
        logger.error("tree-sitter-javascript not installed — AST indexing disabled: %s", exc)
        return {"nodes": [], "edges": [], "dep_error": str(exc)}

    lang = Language(tsjs.language())
    parser = Parser(lang)
    tree = parser.parse(content)

    module_path = scoped_module_path(source_id, source_path)
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    seen_edges: dict[tuple[str, str], dict] = {}
    _js_structural(tree.root_node, module_path, source_path, nodes, current_class=None)
    _js_call_graph(tree.root_node, module_path, source_path, edges, seen_edges, current_scope=None, current_class=None)
    return {"nodes": list(nodes.values()), "edges": edges}


# #13510: the grammars here cannot parse Cython, so the two Cython members of
# PYTHON_EXTENSIONS are held back rather than mapped to the Python extractor.
# Measured: on a file declaring ``cdef add``, ``cpdef scale`` and ``def normal``,
# tree-sitter-python sees only ``normal`` — the cdef/cpdef definitions become
# invisible while calls to them survive as unresolvable edges. That is worse than
# not indexing the file, which is why this list exists instead of a blanket map.
_NO_GRAMMAR_EXTENSIONS: "frozenset[str]" = frozenset({".pyx", ".pxd"})

# #13510: a stub shares its implementation's module path — ``module_path_from_rel_path``
# strips the suffix, so ``foo.py`` and ``foo.pyi`` compute the *same* node ids and the
# stub's declarations would overwrite the real ones in the shared collection. Held back
# until node identity carries the extension (#13824). Distinct from the set above: the
# grammar reads these fine, the identity scheme cannot tell them apart.
_COLLIDING_STUB_EXTENSIONS: "frozenset[str]" = frozenset({".pyi"})

_HELD_BACK_EXTENSIONS: "frozenset[str]" = _NO_GRAMMAR_EXTENSIONS | _COLLIDING_STUB_EXTENSIONS

# #13510: derived from the canonical registry in ``utils/file_categorization``
# rather than restated here, so "what the platform calls source code" and "what the
# indexer will read" cannot drift apart silently. ``.ts``/``.tsx`` were already
# parsed with the JavaScript grammar; ``.mts``/``.cts`` join them on the same terms.
_EXTRACTORS: dict[str, Any] = {
    **{ext.lower(): extract_python for ext in PYTHON_EXTENSIONS - _HELD_BACK_EXTENSIONS},
    **{ext.lower(): extract_javascript for ext in JS_EXTENSIONS | TS_EXTENSIONS | VUE_EXTENSIONS},
}

# Extensions the canonical registry calls code but this indexer has no extractor
# for. Files with these extensions are *counted* as skipped (#13510) — previously
# they were dropped during collection, so they could not appear in any total and a
# partially-covered graph reported itself as complete.
#
# Lowercased because the walk matches on ``suffix.lower()``. The registry carries
# uppercase members (``.R``, ``.Rmd``, ``.S``) that would otherwise sit in this set
# and never match anything — invisible again, which is the defect this issue fixes.
UNSUPPORTED_CODE_EXTENSIONS: "frozenset[str]" = frozenset(ext.lower() for ext in ALL_CODE_EXTENSIONS) - frozenset(
    _EXTRACTORS
)


class CodeIndexer:
    """Index source files into ChromaDB using AST extraction.

    Mirrors DocIndexer's SHA-256 hash cache + upsert pattern.
    Each function/class node becomes one ChromaDB document; each resolved
    call edge becomes a second document (``record_type == "edge"``, #13469)
    in the same collection — no fourth store, per the #13467 umbrella.
    """

    def __init__(
        self,
        collection: Any,
        embed_model: Any,
        source_id: str,  # the REGISTRY source every record is stamped with and every read is filtered by (#21010)
        cache_file: Path | None = None,  # None: the shared user cache (index_cache_paths, #19553)
        lease: "Callable[[], Awaitable[None]] | None" = None,  # awaited before every write; raises WriteFenced
    ) -> None:
        self._collection = collection
        self._lease = lease
        self._embed_model = embed_model
        self._source_id = require_source_id(source_id, "code-graph index")
        self._cache_file = cache_file or code_index_hashes()
        # #21316: read once per indexer, not per cache save (saved after every file).
        self._grammar_versions = installed_grammar_versions()
        self._cache_version = cache_version(self._grammar_versions)
        self._report_discard: Callable[[], None] | None = None  # why the loaded cache was discarded, unlogged
        self._hash_cache: dict[str, str] = self._load_cache()
        # Node ids known to the collection plus everything indexed so far this run; lazily seeded (#13469) so
        # cross-file/cross-run call resolution does not require reprocessing every source file on every run.
        self._known_ids: set[str] | None = None
        self._pruner = GraphPruner(  # #23514
            self._read, self._write, collection, self._source_id, self._forget_file, self._forget_hash
        )
        # #22985: during index_directory, file -> (caller id, edge, first resolution) of its unresolved calls
        self._late_edges: dict[str, list[tuple[str, dict, ResolvedCall]]] | None = None
        self._failed_node_ids: set[str] = set()  # this run's nodes whose store failed: their callers retry
        self._pacer: SavePacer | None = None  # set during a directory run: the cache is saved every so often

    async def _read(self, **kwargs: Any) -> Any:
        """``collection.get`` for a sync or an async collection (#22435)."""
        return await call_collection(self._collection.get, **kwargs)

    async def _write(self, write: Callable[..., Any], **kwargs: Any) -> None:
        """A graph write, fenced on the build's lease and drained if cancelled (#22435, window: call_collection).

        Callers pass the bound collection method (``self._collection.upsert``), never its name: the raw-vector-write
        guard (retrieval_invalidation_20958_test) finds writes by that attribute.
        """
        await call_collection(write, lease=self._lease, **kwargs)

    def _cache_key(self, rel_path: str) -> str:
        """The hash-cache key of *rel_path* in THIS source: two sources share one cache file (#21010)."""
        return f"{self._source_id}{NODE_NAMESPACE_SEP}{rel_path}"

    async def index_file(self, file_path: str, root_dir: str, force: bool = False) -> CodeIndexResult:
        """Extract AST nodes+edges from file_path and upsert into ChromaDB."""
        result = CodeIndexResult()
        ext = Path(file_path).suffix.lower()
        if ext not in _EXTRACTORS:
            result.skipped += 1
            return result

        rel_path = str(Path(file_path).relative_to(root_dir))
        extracted = await self._extract_file(file_path, rel_path, ext, force, result)
        if extracted is None:
            return result

        await self._ensure_known_ids()
        # #13509: the graph shape is identical, so every embedding would be
        # recomputed for the same text. Everything else is still rewritten — a
        # stale line makes "go to definition" drift. The refresh declines (and
        # we fall through to a full index) when a record it would patch is not
        # actually in the collection.
        refreshed = extracted.get("shape_unchanged") and await self._refresh_line_ranges(rel_path, extracted, result)
        if not refreshed:
            reuse = not (force or is_reembedding(self._hash_cache, self._source_id))
            await self._index_extraction(rel_path, extracted, result, reuse)
        clean = not (result.failed or result.errors)  # both write paths prune; a failed write keeps them (#23514)
        relink = clean and await self._pruner.prune_file(rel_path, extracted, result, self._known_ids)
        if result.failed or result.errors:
            self._forget_file(rel_path)  # a file with a failed write is not indexed: the next run retries it (#22435)
        else:
            self._update_hash_cache(file_path, rel_path, extracted.get("shape"))
            if relink:
                self._forget_hash(rel_path)
        return result

    async def _extract_file(
        self, file_path: str, rel_path: str, ext: str, force: bool, result: CodeIndexResult
    ) -> dict | None:
        """Hash-check, read and extract one file; updates *result* and returns
        None on skip/failure. Split from index_file() to keep it under 30 lines."""
        if not force:
            self._log_discarded_cache()
            current_hash = await asyncio.to_thread(self._compute_hash, file_path)  # yields on a skip too (#22621)
            if current_hash and self._hash_cache.get(self._cache_key(rel_path)) == current_hash:
                result.skipped += 1
                return None
        try:
            # #7467: was sync `Path(file_path).read_bytes()` blocking the event loop
            # during code indexing of potentially-large source files.
            content = await asyncio.to_thread(Path(file_path).read_bytes)
        except OSError as e:
            result.failed += 1
            result.errors.append(str(e))
            return None
        extracted = await asyncio.to_thread(_EXTRACTORS[ext], rel_path, content, self._source_id)
        if extracted.get("dep_error"):
            result.failed += 1
            result.errors.append(f"{rel_path}: missing dependency — {extracted['dep_error']}")
            return None
        extracted["shape"] = self._shape_of(extracted)
        extracted["shape_unchanged"] = not force and self._shape_unchanged(rel_path, extracted["shape"])
        return extracted

    def _shape_unchanged(self, rel_path: str, current: str | None) -> bool:
        """Whether *rel_path* produced exactly the graph shape stored last run.

        The import is deferred so ``code_indexer`` degrades rather than failing
        to import if the ``code_intelligence`` package chain is unavailable in a
        standalone worker context. Any import failure answers False — re-analyse.
        """
        try:
            from code_intelligence.fingerprinting.graph_shape import shape_matches  # noqa: PLC0415
        except Exception:  # pragma: no cover - defensive
            return False
        return shape_matches(self._hash_cache.get(_SIGNATURE_KEY_PREFIX + self._cache_key(rel_path)), current)

    @staticmethod
    def _shape_of(extracted: dict) -> str | None:
        """Fingerprint the extractor's own output (#13509).

        Language-agnostic on purpose: it reads the emitted nodes/edges rather
        than re-parsing the source, so it cannot disagree with what gets
        persisted the way an AST-derived signature did.
        """
        try:
            from code_intelligence.fingerprinting.graph_shape import (  # noqa: PLC0415
                compute_graph_shape_fingerprint,
            )

            return compute_graph_shape_fingerprint(extracted)
        except Exception:
            return None

    def _node_refresh_batch(self, nodes: list[dict], rel_path: str) -> tuple[list, list, list]:
        """Full node records for the skip path — everything but the embedding."""
        return (
            [n["id"] for n in nodes],
            [_node_document(n, rel_path) for n in nodes],
            [_node_metadata(n, rel_path, self._source_id) for n in nodes],
        )

    def _edge_refresh_batch(self, resolved_by_source: dict, rel_path: str) -> tuple[list, list, list]:
        """Full edge records, with call resolution recomputed (#13509 review).

        ``target_id``/``resolved``/``origin``/``candidate_count`` come from
        ``resolve_call`` against ``_known_ids``, which grows as other files are
        indexed — so they are NOT a function of this file's extracted edges and
        the shape fingerprint cannot cover them. Left alone, a call to a
        then-unknown function would stay ``resolved: False`` forever once the
        caller's own shape settled, silently under-reporting ``find_callers``.
        Re-resolving here costs no embedding.
        """
        ids, documents, metadatas = [], [], []
        for caller_id, calls in resolved_by_source.items():
            for edge, resolved in calls:
                ids.append(edge_id(caller_id, edge["target_name"]))
                documents.append(f"CALLS {edge['target_name']}")
                metadatas.append(_build_edge_metadata(caller_id, edge, resolved, rel_path, self._source_id))
        return ids, documents, metadatas

    async def _refresh_line_ranges(self, rel_path: str, extracted: dict, result: CodeIndexResult) -> bool:
        """Rewrite this file's records without recomputing a single embedding.

        Returns False when the caller must fall back to a full index. The
        embedding is the only thing reused; metadata, documents and edge
        resolution are all written afresh, so a skipped file lands in the same
        state a full index would leave it, minus the embedding-model calls.
        """
        nodes = extracted["nodes"]
        edges = extracted.get("edges") or []
        self._known_ids.update(n["id"] for n in nodes)
        if not nodes:
            return True

        n_ids, n_docs, n_meta = self._node_refresh_batch(nodes, rel_path)
        resolved_by_source = self._resolve_edges(edges)
        e_ids, e_docs, e_meta = self._edge_refresh_batch(resolved_by_source, rel_path)
        ids = n_ids + e_ids

        write_args = await refresh_write_args(self._read, ids, n_docs + e_docs)
        if write_args is None:
            # Patching a record an earlier run failed to write would report success
            # while it stayed missing. A full index re-upserts instead.
            logger.info("%s: records missing from the collection, re-indexing instead of refreshing", rel_path)
            return False

        await self._apply_refresh(rel_path, extracted, result, ids, n_meta + e_meta, write_args, len(nodes))
        self._record_refresh(rel_path, resolved_by_source, result, len(nodes))
        return True

    def _record_refresh(self, rel_path: str, resolved_by_source: dict, result: CodeIndexResult, nodes: int) -> None:
        """Count a refreshed file and queue its unresolved calls for the late pass, as a full index does (#22985)."""
        result.nodes += nodes
        unresolved = self._count_resolutions(resolved_by_source, result)
        if unresolved and not result.failed:  # a failed refresh is re-indexed in full next run
            self._queue_late_edges(rel_path, unresolved)

    def _queue_late_edges(self, rel_path: str, calls: list) -> None:
        """Hold *rel_path*'s unresolved calls for the late pass; no-op outside a directory run."""
        if self._late_edges is not None:
            self._late_edges[rel_path] = calls

    async def _apply_refresh(
        self,
        rel_path: str,
        extracted: dict,
        result: CodeIndexResult,
        ids: list,
        metadatas: list,
        write_args: dict,
        node_count: int,
    ) -> None:
        """Write the refreshed records; on failure clear the stored fingerprint."""
        try:
            await self._write(self._collection.update, ids=ids, metadatas=metadatas, **write_args)
            result.success += node_count
        except WriteFenced:
            raise
        except Exception as exc:
            # Fail open: a failed refresh must not leave the cache claiming the
            # file is current, or the drift becomes permanent.
            logger.warning("%s: record refresh failed, forcing re-index next run: %s", rel_path, exc)
            extracted["shape"] = None
            result.failed += node_count

    def _forget_file(self, rel_path: str) -> None:
        """Drop the stored hash and fingerprint of *rel_path*, so a hash skip cannot hide a failed write."""
        key = self._cache_key(rel_path)
        if (self._hash_cache.pop(key, None), self._hash_cache.pop(_SIGNATURE_KEY_PREFIX + key, None)) != (None, None):
            self._save_cache()

    def _forget_hash(self, rel_path: str) -> None:
        """Drop only the hash of *rel_path*: the next run re-resolves its calls and keeps its embeddings (#23514)."""
        self._forget_hashes([rel_path])

    def _forget_hashes(self, rel_paths) -> None:
        """Drop the hash of each of *rel_paths*, then save once."""
        dropped = [self._hash_cache.pop(self._cache_key(rel_path), None) for rel_path in rel_paths]
        if any(dropped):
            self._save_cache()

    def _update_hash_cache(self, file_path: str, rel_path: str, shape: str | None = None) -> None:
        new_hash = self._compute_hash(file_path)
        if new_hash:
            self._hash_cache[self._cache_key(rel_path)] = new_hash
            # A missing fingerprint clears a stored one, so the next run takes the full path.
            key = _SIGNATURE_KEY_PREFIX + self._cache_key(rel_path)
            if shape:
                self._hash_cache[key] = shape
            else:
                self._hash_cache.pop(key, None)
            if self._pacer is None:
                self._save_cache()
            else:
                self._pacer.pending += 1

    async def index_directory(
        self,
        root_dir: str,
        force: bool = False,
    ) -> CodeIndexResult:
        """Walk *root_dir* recursively and index every supported source file.

        Skips hidden directories (starting with '.') and node_modules/venv/
        directories to avoid indexing third-party code.

        A process-level asyncio.Lock serialises concurrent calls that share the
        same cache file, preventing last-write-wins cache corruption (#4895).
        """
        async with _get_cache_lock(str(self._cache_file)):
            # Reload cache and node ids inside the lock: this batch starts from a fresh snapshot (#4895, #13469).
            self._hash_cache = self._load_cache()
            await self._check_cache_against_graph()
            self._known_ids = await self._seed_known_ids_from_collection()

            aggregate = CodeIndexResult()
            paths, unsupported = await self._collect_source_files(root_dir)
            record_unsupported_code(aggregate, unsupported)
            await self._index_paths(paths, root_dir, force, aggregate)
            await self._pruner.prune_missing_files(root_dir, {str(p.relative_to(root_dir)) for p in paths}, aggregate)
            self._known_ids = None  # a pruned id must not resolve a later call: seeded again on next use (#23514)
            aggregate.files_with_extractor = len(paths)
            aggregate.files_total = len(paths) + len(unsupported)
            finished = finish_reembedding(self._hash_cache, self._source_id, aggregate)
            await self._write_provenance(root_dir, aggregate, finished)
            if finished:
                self._save_cache()
            message = "code_indexer: source %s force=%s: %d unit(s) embedded, %d kept their stored embedding"
            logger.info(message, self._source_id, force, aggregate.embedded, aggregate.reused)
            return aggregate

    async def _check_cache_against_graph(self) -> None:
        """Drop cache entries an emptied collection or another embedding model has made untrue (#23514)."""
        emptied = await forget_emptied_source(self._read, self._hash_cache, self._source_id, logger)
        recorded = await load_graph_provenance(self._collection, self._source_id)
        previous = recorded.embedding_model if recorded else ""
        model = embedding_model_name(self._embed_model)
        if mark_embedding_model(self._hash_cache, self._source_id, model, previous, logger) or emptied:
            self._save_cache()

    async def _embed_provenance(self, document: str) -> "list[float] | None":
        """Embed the provenance record, or None (logged) when the model fails.

        A collection's vector dimension is fixed by its first insert: a placeholder would break later upserts.
        """
        try:
            return await asyncio.to_thread(self._embed_model.get_text_embedding, document)
        except Exception as exc:
            logger.warning("code_indexer: could not embed graph provenance, not recording it: %s (#13508)", exc)
            return None

    async def _write_provenance(self, root_dir: str, aggregate: CodeIndexResult, model_changed: bool = False) -> None:
        """Persist how this run built the graph (#13508).

        Best-effort: a store failure must not fail a graph that indexed correctly (a missing record reads "unknown").
        """
        provenance = await self._build_provenance(root_dir, aggregate)
        if provenance is None:
            return
        document = f"code graph built at {provenance.indexed_at_commit or 'unknown commit'} from {provenance.root_dir}"
        record, pid = {"record_type": _PROVENANCE_RECORD_TYPE, **asdict(provenance)}, provenance_id(self._source_id)
        try:
            again = model_changed or is_reembedding(self._hash_cache, self._source_id)  # its vector is old too
            if again or not await self._pruner.keep_stored_provenance(pid, document, record):
                if (embedding := await self._embed_provenance(document)) is None:
                    return
                await self._write(
                    self._collection.upsert, ids=[pid], embeddings=[embedding], documents=[document], metadatas=[record]
                )
        except WriteFenced:
            raise
        except Exception as exc:
            logger.warning("code_indexer: could not write graph provenance: %s (#13508)", exc)
            return
        _log_provenance(provenance)

    async def _build_provenance(self, root_dir: str, aggregate: CodeIndexResult) -> "GraphProvenance | None":
        """Assemble the record, counting the graph rather than the run (#13508).

        The distinction matters and was wrong in the first draft of this feature:
        an incremental run hash-skips every unchanged file and therefore extracts
        nothing, so per-run counters would overwrite a healthy record with
        ``nodes=0, resolution_rate=0.0``. The stated purpose of these numbers is
        that a resolver regression shows up as a value going *down* — a value that
        drops to zero on every no-op nightly run can never do that.

        So the graph totals are read back from the collection, which is the graph,
        and the run's own outcome is recorded beside them under ``last_run_*``.
        """
        totals = await self._count_graph_records()
        if totals is None:
            return None
        return await self._provenance_record(root_dir, aggregate, totals)

    async def _provenance_record(
        self, root_dir: str, aggregate: CodeIndexResult, totals: "tuple[int, int, int]"
    ) -> GraphProvenance:
        """Build the record from the graph totals and the run's own outcome (#13508)."""
        nodes, edges, resolved = totals
        return GraphProvenance(
            source_id=self._source_id,
            root_dir=str(Path(root_dir).resolve()),
            indexed_at_commit=await asyncio.to_thread(_git_head_commit, root_dir),
            indexed_at=datetime.now(timezone.utc).isoformat(),
            extractor_version=EXTRACTOR_VERSION,
            grammar_versions=grammar_versions_json(self._grammar_versions),
            embedding_model=recorded_model(self._hash_cache, self._source_id, embedding_model_name(self._embed_model)),
            files_with_extractor=aggregate.files_with_extractor,
            files_total=aggregate.files_total,
            nodes=nodes,
            edges=edges,
            resolved_edges=resolved,
            unresolved_edges=edges - resolved,
            last_run_nodes_stored=aggregate.success,
            last_run_failures=aggregate.failed,
        )

    async def _count_graph_records(self) -> "tuple[int, int, int] | None":
        """Return ``(nodes, edges, resolved_edges)`` held in the collection, or None.

        None means the store could not be counted, and the caller then writes no
        record at all — leaving the previous one in place rather than replacing it
        with numbers this run could not verify.
        """
        try:
            nodes = await self._fold_graph("node", [], count_ids, 0)
            edges, resolved = await self._fold_graph("edge", ["metadatas"], tally_flagged("resolved"), (0, 0))
        except Exception as exc:
            logger.warning("code_indexer: could not count graph records: %s (#13508)", exc)
            return None
        return nodes, edges, resolved

    def _fold_graph(
        self, record_type: str, include: list[str], fold: Callable[[Any, Mapping[str, Any]], Any], initial: Any
    ) -> Awaitable[Any]:
        """Fold this source's ``record_type`` records page by page (#23426): no whole-collection read."""
        where = graph_where(self._source_id, {"record_type": {"$eq": record_type}})
        return fold_pages(self._read, page_size=PAGE, fold=fold, initial=initial, where=where, include=include)

    @staticmethod
    async def _collect_source_files(root_dir: str) -> "tuple[list[Path], list[Path]]":
        """Return ``(indexable, unsupported)`` files under *root_dir*.

        *unsupported* are files the canonical registry classifies as code but for
        which this indexer has no extractor (#13510). They are returned rather than
        discarded so the caller can count them: dropping them here is what let the
        indexer report full coverage of a corpus it had never fully seen.
        """
        root = Path(root_dir)

        def _walk() -> "tuple[list[Path], list[Path]]":
            found: list[Path] = []
            unsupported: list[Path] = []
            for path in sorted(root.rglob("*")):
                # #13510: match against the path *below* root. Testing `path.parts`
                # tested the absolute path, so any component above root — a checkout
                # under `.worktrees/`, a home directory, a `.cache` — matched the
                # hidden-directory rule and the walk silently collected nothing.
                relative_parts = path.relative_to(root).parts
                if path.is_dir() or is_skipped_path(path, root) or any(p.startswith(".") for p in relative_parts):
                    continue
                suffix = path.suffix.lower()
                if suffix in _EXTRACTORS:
                    found.append(path)
                elif suffix in UNSUPPORTED_CODE_EXTENSIONS:
                    unsupported.append(path)
            return found, unsupported

        return await asyncio.to_thread(_walk)

    async def _ensure_known_ids(self) -> None:
        """Seed ``self._known_ids`` once, lazily, for standalone index_file() callers.

        index_directory() seeds eagerly (and refreshes) at the top of its own
        run; this only fires the first time a CodeIndexer is used via
        index_file() directly (as the tests do).
        """
        if self._known_ids is None:
            self._known_ids = await self._seed_known_ids_from_collection()

    async def _seed_known_ids_from_collection(self) -> set[str]:
        """Return the set of node ids already upserted into the collection (#13469).

        Only THIS source's records seed it (#21010): the resolver's suffix scan walks these ids, so a
        collection-wide seed would resolve a call into another source's node. Legacy unscoped rows carry no
        ``source_id`` and are not seeded; the client-side ``node_kind`` filter keeps edge documents out.
        """
        try:
            where = graph_where(self._source_id, {"source": {"$eq": "autobot_code"}})
            fold = collect_ids_with("node_kind")
            return await fold_pages(
                self._read, page_size=PAGE, fold=fold, initial=SuffixIndexedIds(), where=where, include=["metadatas"]
            )
        except Exception as e:
            logger.warning("Could not seed known code-graph node ids from collection: %s", e)
            return SuffixIndexedIds()

    async def _index_extraction(self, rel_path: str, extracted: dict, result: CodeIndexResult, reuse: bool) -> None:
        """Register nodes, upsert them, resolve their outgoing edges, upsert those too."""
        nodes = extracted["nodes"]
        node_embeddings: dict[str, list[float]] = {}
        plans = await plan_node_vectors(self._read, self._embed_model, nodes, rel_path, self._source_id, reuse)
        for node, plan in zip(nodes, plans):
            result.embedded += not plan.reused
            result.reused += plan.reused
            if plan.vector is not None and (plan.current or await self._upsert_node(node, rel_path, plan.vector)):
                result.success += 1
                node_embeddings[node["id"]] = plan.vector
                self._known_ids.add(node["id"])  # a target whose store failed must not resolve a call to it
            else:
                result.failed += 1
                self._failed_node_ids.add(node["id"])

        result.nodes += len(nodes)

        resolved_by_source = self._resolve_edges(extracted["edges"])
        unresolved = self._count_resolutions(resolved_by_source, result)
        kept = {node["id"] for node, plan in zip(nodes, plans) if plan.reused}
        if not await self._upsert_edges(resolved_by_source, rel_path, node_embeddings, kept):
            result.errors.append(f"{rel_path}: failed to upsert call edges")
        elif unresolved:
            # #22985: a later file may define the target. Only edges that were written can be updated: a caller whose
            # node upsert failed has no edge record (_build_edge_batch skips it) and the update would drop its ids.
            self._queue_late_edges(rel_path, [call for call in unresolved if call[0] in node_embeddings])

    @staticmethod
    def _count_resolutions(resolved_by_source: dict, result: CodeIndexResult) -> list:
        """#13508: count what resolution achieved; returns the unresolved calls as (caller id, edge, resolution)."""
        unresolved = []
        for caller_id, calls in resolved_by_source.items():
            for edge, resolved in calls:
                result.edges += 1
                result.resolved_edges += bool(resolved.resolved)
                if not resolved.resolved:
                    unresolved.append((caller_id, edge, resolved))
        result.unresolved_edges += len(unresolved)
        return unresolved

    async def _index_paths(self, paths: list, root_dir: str, force: bool, aggregate: CodeIndexResult) -> None:
        """Index each file, then resolve the calls that pointed at a file visited later (#22985)."""
        self._late_edges, self._failed_node_ids, self._pacer = {}, set(), SavePacer()
        try:
            for path in paths:
                fold_file_result(aggregate, await self.index_file(str(path), root_dir=root_dir, force=force))
                await self._save_cache_if_due()
            await self._re_resolve_late_edges(aggregate)
        except BaseException:
            self._forget_pending_late_files()  # cancellation and WriteFenced still propagate
            raise
        finally:
            if self._pacer.pending:
                self._save_cache()
            self._late_edges = self._pacer = None

    def _forget_pending_late_files(self) -> None:
        """An interrupted run never re-resolved its late edges: its callers lose their hash, not their fingerprint."""
        self._forget_hashes(self._late_edges or {})

    async def _re_resolve_late_edges(self, aggregate: CodeIndexResult) -> None:
        """#22985: resolve the calls a later file defined, now that every node of the run is known."""
        if self._late_edges:
            failed = await re_resolve_late_edges(
                self._late_edges, self._known_ids, self._source_id, self._write_edge_metadata, aggregate
            )
            failed += blocked_by_failed_targets(self._late_edges, self._known_ids, self._failed_node_ids)
            self._forget_hashes(failed)  # their edges stay unresolved: drop the cached hashes so the next run retries

    async def _write_edge_metadata(self, **kwargs: Any) -> None:
        """Rewrite late-resolved edges' metadata; the collection is reached only when an edge changed (#22985)."""
        await self._write(self._collection.update, **kwargs)

    def _resolve_edges(self, edges: list[dict]) -> dict[str, list[tuple[dict, ResolvedCall]]]:
        """Resolve every raw edge's target_name to a node id with honest provenance (#13469, #13482 Q2)."""
        resolved_by_source: dict[str, list[tuple[dict, ResolvedCall]]] = {}
        for edge in edges:
            resolved = resolve_call(edge["target_name"], edge["module_path"], edge["current_class"], self._known_ids)
            resolved_by_source.setdefault(edge["source"], []).append((edge, resolved))
        return resolved_by_source

    async def _upsert_node(self, node: dict, rel_path: str, embedding: list[float]) -> bool:
        """Write one function/class node with the embedding its outgoing edge documents share; False on failure."""
        content = _node_document(node, rel_path)
        metadata: dict[str, Any] = _node_metadata(node, rel_path, self._source_id)
        try:
            await self._write(
                self._collection.upsert,
                ids=[node["id"]],
                embeddings=[embedding],
                documents=[content],
                metadatas=[metadata],
            )
            return True
        except WriteFenced:
            raise
        except Exception as e:
            logger.error("Failed to upsert node %s: %s", node["id"], e)
            return False

    async def _upsert_edges(
        self,
        resolved_by_source: dict[str, list[tuple[dict, ResolvedCall]]],
        rel_path: str,
        node_embeddings: dict[str, list[float]],
        kept: set[str],  # callers whose vector was reused: an identical edge of theirs is not written again
    ) -> bool:
        """Upsert resolved call edges as their own documents (#13469)."""
        batch = _build_edge_batch(resolved_by_source, rel_path, node_embeddings, self._source_id)
        ids, embeddings, documents, metadatas = await edges_to_write(self._read, batch, kept)
        if not ids:
            return True
        try:
            await self._write(
                self._collection.upsert, ids=ids, embeddings=embeddings, documents=documents, metadatas=metadatas
            )
            return True
        except WriteFenced:
            raise
        except Exception as e:
            logger.error("Failed to upsert %d call edges for %s: %s", len(ids), rel_path, e)
            return False

    @staticmethod
    def _compute_hash(file_path: str) -> str:
        try:
            return hashlib.sha256(Path(file_path).read_bytes()).hexdigest()
        except OSError:
            return ""

    def _load_cache(self) -> dict[str, str]:
        """Load the per-file content-hash cache; why it was discarded is logged only if a run consults it (#23514)."""
        entries, self._report_discard = load_hash_cache(self._cache_file, self._cache_version, self._source_id, logger)
        self._saved_cache = dict(entries)  # a save writes only what changed since: other builds share the file
        return entries

    def _log_discarded_cache(self) -> None:
        """Say, once per load, why this unforced run finds nothing cached (#23514)."""
        if self._report_discard:
            self._report_discard()
            self._report_discard = None

    def _save_cache(self) -> None:
        self._saved_cache = save_hash_cache(
            self._cache_file, self._hash_cache, self._saved_cache, self._cache_version, logger
        )
        if self._pacer:
            self._pacer.restart()

    async def _save_cache_if_due(self) -> None:
        """The paced save of a directory run, off the event loop; waited for even when cancelled."""
        if not self._pacer.due():
            return
        args = (self._cache_file, dict(self._hash_cache), self._saved_cache, self._cache_version, logger)

        def save() -> None:  # the thread records what it wrote: a cancel must not leave the old baseline behind
            self._saved_cache = save_hash_cache(*args)

        await drained(asyncio.to_thread(save))
        self._pacer.restart()
