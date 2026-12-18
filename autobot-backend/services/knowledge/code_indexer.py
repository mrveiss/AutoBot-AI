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
import json
import re
import subprocess  # nosec B404  # read-only git queries for graph provenance (#13508)
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from api.source_scope import require_source_id
from autobot_shared.code_graph import ResolvedCall, compute_node_id, resolve_call
from autobot_shared.env_utils import env_int
from autobot_shared.git_probe import run_git
from autobot_shared.logging_manager import get_logger
from services.knowledge.code_call_sites import add_call_site
from services.knowledge.code_graph_provenance import (  # noqa: F401  (re-exported: existing importers use this module)
    _PROVENANCE_RECORD_TYPE,
    GraphProvenance,
    load_graph_provenance,
    provenance_id,
)
from services.knowledge.code_graph_records import (
    WriteFenced,
    _build_edge_batch,
    _build_edge_metadata,
    _node_document,
    _node_metadata,
    call_collection,
)
from services.knowledge.code_graph_scope import NODE_NAMESPACE_SEP, graph_where, scoped_module_path
from services.knowledge.code_index_versioning import (  # noqa: F401  (EXTRACTOR_VERSION re-exported)
    EXTRACTOR_VERSION,
    cache_version,
    grammar_versions_json,
    installed_grammar_versions,
)
from services.knowledge.index_cache_paths import code_index_hashes
from utils.file_categorization import (
    ALL_CODE_EXTENSIONS,
    JS_EXTENSIONS,
    PYTHON_EXTENSIONS,
    SKIP_DIRS,
    TS_EXTENSIONS,
    VUE_EXTENSIONS,
)

logger = get_logger(__name__)

# Process-level locks keyed by cache file path.  Two concurrent index_directory()
# calls that share the same cache file (same CodeIndexer instance or different
# instances pointing at the same path) will serialize through this lock so that
# neither loses the other's cache entries.
_CACHE_FILE_LOCKS: dict[str, asyncio.Lock] = {}


def _get_cache_lock(path: str) -> asyncio.Lock:
    """Return (creating if necessary) the asyncio.Lock for *path*."""
    if path not in _CACHE_FILE_LOCKS:
        _CACHE_FILE_LOCKS[path] = asyncio.Lock()
    return _CACHE_FILE_LOCKS[path]


@dataclass
class CodeIndexResult:
    success: int = 0
    failed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    # #13510: extension -> count of code files this indexer has no grammar for.
    # Reported rather than dropped at collection time, so a consumer can tell an
    # under-covered graph from a complete one.
    unsupported_extensions: dict[str, int] = field(default_factory=dict)
    # #13508: edge-resolution roll-up. Already computed per file to build the edge
    # metadata; totalling it is what turns a resolver regression into a number
    # that goes down, rather than something inferred from a wrong answer later.
    nodes: int = 0
    edges: int = 0
    resolved_edges: int = 0
    unresolved_edges: int = 0
    files_with_extractor: int = 0
    files_total: int = 0


# Key under which the hash cache carries the version that wrote it (EXTRACTOR_VERSION +
# grammar versions, #21316). Deliberately not a valid relative path, so it can never
# collide with a cached file entry.
_CACHE_VERSION_KEY = "::extractor_version"

# #13509: graph-shape fingerprints live in the same cache dict under this prefix,
# so the existing EXTRACTOR_VERSION gate discards them too rather than needing a
# second versioning mechanism. The prefix cannot collide with a relative path.
_SIGNATURE_KEY_PREFIX = "::sig::"

# Bound on the read-only git calls provenance makes; never hard-coded inline.
_GIT_TIMEOUT_SECONDS = env_int("AUTOBOT_CODE_INDEX_GIT_TIMEOUT_SECONDS", 10)


def _count_by_extension(paths: "list[Path]") -> dict[str, int]:
    """Tally *paths* by lowercased suffix (#13510)."""
    counts: dict[str, int] = {}
    for path in paths:
        suffix = path.suffix.lower()
        counts[suffix] = counts.get(suffix, 0) + 1
    return counts


def _log_provenance(provenance: "GraphProvenance") -> None:
    """Log the graph totals and the run's own outcome beside them (#13508)."""
    logger.info(
        "code_indexer: graph provenance commit=%s coverage=%d/%d nodes=%d edges=%d "
        "resolved=%d run(stored=%d failed=%d)",
        provenance.indexed_at_commit[:12] or "unknown",
        provenance.files_with_extractor,
        provenance.files_total,
        provenance.nodes,
        provenance.edges,
        provenance.resolved_edges,
        provenance.last_run_nodes_stored,
        provenance.last_run_failures,
    )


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
        self._hash_cache: dict[str, str] = self._load_cache()
        # Node ids known to the collection plus everything indexed so far this
        # run; lazily seeded (#13469) so cross-file/cross-run call resolution
        # does not require every source file to be reprocessed on every run.
        self._known_ids: set[str] | None = None
        # #22985: during index_directory, file -> (edges, unresolved count): a later file may define the target
        self._late_edges: dict[str, tuple[list[dict], int]] | None = None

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
            await self._index_extraction(rel_path, extracted, result)
        if result.failed or result.errors:
            self._forget_file(rel_path)  # a file with a failed write is not indexed: the next run retries it (#22435)
        else:
            self._update_hash_cache(file_path, rel_path, extracted.get("shape"))
        return result

    async def _extract_file(
        self, file_path: str, rel_path: str, ext: str, force: bool, result: CodeIndexResult
    ) -> dict | None:
        """Hash-check, read and extract one file; updates *result* and returns
        None on skip/failure. Split from index_file() to keep it under 30 lines."""
        if not force:
            current_hash = self._compute_hash(file_path)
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
        extracted = _EXTRACTORS[ext](rel_path, content, self._source_id)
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

    def _edge_refresh_batch(self, edges: list[dict], rel_path: str) -> tuple[list, list, list]:
        """Full edge records, with call resolution recomputed (#13509 review).

        ``target_id``/``resolved``/``origin``/``candidate_count`` come from
        ``resolve_call`` against ``_known_ids``, which grows as other files are
        indexed — so they are NOT a function of this file's extracted edges and
        the shape fingerprint cannot cover them. Left alone, a call to a
        then-unknown function would stay ``resolved: False`` forever once the
        caller's own shape settled, silently under-reporting ``find_callers``.
        Re-resolving here costs no embedding.
        """
        ids: list[str] = []
        documents: list[str] = []
        metadatas: list[dict] = []
        for caller_id, calls in self._resolve_edges(edges).items():
            for edge, resolved in calls:
                ids.append(f"edge::{caller_id}::{edge['target_name']}")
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
        e_ids, e_docs, e_meta = self._edge_refresh_batch(edges, rel_path)
        ids = n_ids + e_ids

        if not await self._all_records_exist(ids):
            # ChromaDB's update() silently drops unknown ids, so patching a
            # record an earlier run failed to write would report success while
            # the record stayed missing — permanently, since the content hash is
            # cached either way. A full index re-upserts instead.
            logger.info("%s: records missing from the collection, re-indexing instead of refreshing", rel_path)
            return False

        await self._apply_refresh(rel_path, extracted, result, ids, n_docs + e_docs, n_meta + e_meta, len(nodes))
        result.nodes += len(nodes)
        result.edges += len(e_ids)
        return True

    async def _apply_refresh(
        self,
        rel_path: str,
        extracted: dict,
        result: CodeIndexResult,
        ids: list,
        documents: list,
        metadatas: list,
        node_count: int,
    ) -> None:
        """Write the refreshed records; on failure clear the stored fingerprint."""
        try:
            await self._write(self._collection.update, ids=ids, documents=documents, metadatas=metadatas)
            result.success += node_count
        except WriteFenced:
            raise
        except Exception as exc:
            # Fail open: a failed refresh must not leave the cache claiming the
            # file is current, or the drift becomes permanent.
            logger.warning("%s: record refresh failed, forcing re-index next run: %s", rel_path, exc)
            extracted["shape"] = None
            result.failed += node_count

    async def _all_records_exist(self, ids: list[str]) -> bool:
        """Whether every id is already in the collection.

        A lookup failure answers False — re-indexing costs embeddings, while
        wrongly assuming presence loses the records for good.
        """
        if not ids:
            return True
        try:
            found = await self._read(ids=ids, include=[])
        except Exception as exc:
            logger.warning("record presence check failed, re-indexing: %s", exc)
            return False
        return set(found.get("ids") or []) >= set(ids)

    def _forget_file(self, rel_path: str) -> None:
        """Drop the stored hash and fingerprint of *rel_path*, so a hash skip cannot hide a failed write."""
        key = self._cache_key(rel_path)
        if (self._hash_cache.pop(key, None), self._hash_cache.pop(_SIGNATURE_KEY_PREFIX + key, None)) != (None, None):
            self._save_cache()

    def _update_hash_cache(self, file_path: str, rel_path: str, shape: str | None = None) -> None:
        new_hash = self._compute_hash(file_path)
        if new_hash:
            self._hash_cache[self._cache_key(rel_path)] = new_hash
            # A missing fingerprint clears any stored one, so the next run takes
            # the full path rather than comparing against a stale fingerprint.
            key = _SIGNATURE_KEY_PREFIX + self._cache_key(rel_path)
            if shape:
                self._hash_cache[key] = shape
            else:
                self._hash_cache.pop(key, None)
            self._save_cache()

    @staticmethod
    def _record_unsupported(aggregate: CodeIndexResult, unsupported: list) -> None:
        """#13510: code the registry recognises but no grammar here can read.

        Counted rather than dropped, so a partially covered graph says so.
        """
        aggregate.skipped += len(unsupported)
        if unsupported:
            aggregate.unsupported_extensions = _count_by_extension(unsupported)
            logger.info(
                "code_indexer: %d code file(s) skipped — no extractor for %s (#13510)",
                len(unsupported),
                sorted(aggregate.unsupported_extensions),
            )

    @staticmethod
    def _accumulate(aggregate: CodeIndexResult, result: CodeIndexResult) -> None:
        """Fold one file's result into the directory aggregate."""
        aggregate.success += result.success
        aggregate.failed += result.failed
        aggregate.skipped += result.skipped
        aggregate.errors.extend(result.errors)
        aggregate.nodes += result.nodes
        aggregate.edges += result.edges
        aggregate.resolved_edges += result.resolved_edges
        aggregate.unresolved_edges += result.unresolved_edges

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
            # Reload cache and known node ids inside the lock so this batch
            # starts from the freshest snapshot of both (#4895, #13469).
            self._hash_cache = self._load_cache()
            self._known_ids = await self._seed_known_ids_from_collection()

            aggregate = CodeIndexResult()
            paths, unsupported = await self._collect_source_files(root_dir)
            self._record_unsupported(aggregate, unsupported)
            await self._index_paths(paths, root_dir, force, aggregate)
            aggregate.files_with_extractor = len(paths)
            aggregate.files_total = len(paths) + len(unsupported)
            await self._write_provenance(root_dir, aggregate)
            return aggregate

    async def _embed_provenance(self, document: str) -> "list[float] | None":
        """Embed the provenance record, or None (logged) when the model fails.

        The docs collection's vector dimension is fixed by its first insert: a placeholder vector would be
        *accepted* on an empty one and break every later real upsert, so the record uses the real model.
        """
        try:
            return await asyncio.to_thread(self._embed_model.get_text_embedding, document)
        except Exception as exc:
            logger.warning("code_indexer: could not embed graph provenance, not recording it: %s (#13508)", exc)
            return None

    async def _write_provenance(self, root_dir: str, aggregate: CodeIndexResult) -> None:
        """Persist how this run built the graph (#13508).

        Best-effort: a graph that indexed correctly must not be reported as failed because its provenance could
        not be stored. A missing record already means "unknown" to every reader, which is the safe reading.
        """
        provenance = await self._build_provenance(root_dir, aggregate)
        if provenance is None:
            return
        document = f"code graph built at {provenance.indexed_at_commit or 'unknown commit'} from {provenance.root_dir}"
        if (embedding := await self._embed_provenance(document)) is None:
            return
        try:
            await self._write(
                self._collection.upsert,
                ids=[provenance_id(self._source_id)],
                embeddings=[embedding],
                documents=[document],
                metadatas=[{"record_type": _PROVENANCE_RECORD_TYPE, **asdict(provenance)}],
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
            node_ids = await self._read(
                where=graph_where(self._source_id, {"record_type": {"$eq": "node"}}), include=[]
            )
            edge_records = await self._read(
                where=graph_where(self._source_id, {"record_type": {"$eq": "edge"}}),
                include=["metadatas"],
            )
        except Exception as exc:
            logger.warning("code_indexer: could not count graph records: %s (#13508)", exc)
            return None
        edge_metadatas = (edge_records or {}).get("metadatas") or []
        resolved = sum(1 for m in edge_metadatas if isinstance(m, dict) and str(m.get("resolved")).lower() == "true")
        return len((node_ids or {}).get("ids") or []), len(edge_metadatas), resolved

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
                if path.is_dir() or any(part.startswith(".") or part in SKIP_DIRS for part in relative_parts):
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
            existing = await self._read(
                where=graph_where(self._source_id, {"source": {"$eq": "autobot_code"}}),
                include=["metadatas"],
            )
            ids = existing.get("ids") or []
            metadatas = existing.get("metadatas") or []
            return {nid for nid, meta in zip(ids, metadatas) if meta and meta.get("node_kind")}
        except Exception as e:
            logger.warning("Could not seed known code-graph node ids from collection: %s", e)
            return set()

    async def _index_extraction(self, rel_path: str, extracted: dict, result: CodeIndexResult) -> None:
        """Register nodes, upsert them, resolve their outgoing edges, upsert those too."""
        nodes = extracted["nodes"]
        self._known_ids.update(n["id"] for n in nodes)

        node_embeddings: dict[str, list[float]] = {}
        for node in nodes:
            embedding = await self._upsert_node(node, rel_path)
            if embedding is not None:
                result.success += 1
                node_embeddings[node["id"]] = embedding
            else:
                result.failed += 1

        result.nodes += len(nodes)

        resolved_by_source = self._resolve_edges(extracted["edges"])
        unresolved = self._count_resolutions(resolved_by_source, result)
        if unresolved and self._late_edges is not None:
            self._late_edges[rel_path] = (extracted["edges"], unresolved)  # #22985: a later file may define the target
        if not await self._upsert_edges(resolved_by_source, rel_path, node_embeddings):
            result.errors.append(f"{rel_path}: failed to upsert call edges")

    @staticmethod
    def _count_resolutions(resolved_by_source: dict, result: CodeIndexResult) -> int:
        """#13508: count what resolution achieved while the outcome is in hand; returns the unresolved calls."""
        unresolved = 0
        for calls in resolved_by_source.values():
            for _edge, resolved in calls:
                result.edges += 1
                result.resolved_edges += bool(resolved.resolved)
                unresolved += not resolved.resolved
        result.unresolved_edges += unresolved
        return unresolved

    async def _index_paths(self, paths: list, root_dir: str, force: bool, aggregate: CodeIndexResult) -> None:
        """Index each file, then resolve the calls that pointed at a file visited later (#22985)."""
        self._late_edges = {}
        try:
            for path in paths:
                self._accumulate(aggregate, await self.index_file(str(path), root_dir=root_dir, force=force))
            await self._re_resolve_late_edges(aggregate)
        finally:
            self._late_edges = None

    async def _re_resolve_late_edges(self, aggregate: CodeIndexResult) -> None:
        """#22985: a forward call stayed ``resolved: False`` (each file saw only earlier files' nodes); fix it
        now that every node of the run is known. Records are updated, so no embedding is recomputed."""
        for rel_path, (edges, unresolved) in (self._late_edges or {}).items():
            ids, documents, metadatas = self._edge_refresh_batch(edges, rel_path)
            try:
                await self._write(self._collection.update, ids=ids, documents=documents, metadatas=metadatas)
            except WriteFenced:
                raise
            except Exception as exc:
                logger.warning("%s: late call resolution failed, edges stay as first written: %s", rel_path, exc)
                continue
            fixed = unresolved - sum(1 for meta in metadatas if not meta["resolved"])
            aggregate.resolved_edges += fixed
            aggregate.unresolved_edges -= fixed

    def _resolve_edges(self, edges: list[dict]) -> dict[str, list[tuple[dict, ResolvedCall]]]:
        """Resolve every raw edge's target_name to a node id with honest provenance (#13469, #13482 Q2)."""
        resolved_by_source: dict[str, list[tuple[dict, ResolvedCall]]] = {}
        for edge in edges:
            resolved = resolve_call(edge["target_name"], edge["module_path"], edge["current_class"], self._known_ids)
            resolved_by_source.setdefault(edge["source"], []).append((edge, resolved))
        return resolved_by_source

    async def _upsert_node(self, node: dict, rel_path: str) -> list[float] | None:
        """Upsert one function/class node. Returns its embedding on success (reused
        for that node's outgoing edge documents to avoid extra model calls),
        None on failure."""
        content = _node_document(node, rel_path)
        metadata: dict[str, Any] = _node_metadata(node, rel_path, self._source_id)
        try:
            embedding = await asyncio.to_thread(self._embed_model.get_text_embedding, content)
            await self._write(
                self._collection.upsert,
                ids=[node["id"]],
                embeddings=[embedding],
                documents=[content],
                metadatas=[metadata],
            )
            return embedding
        except WriteFenced:
            raise
        except Exception as e:
            logger.error("Failed to upsert node %s: %s", node["id"], e)
            return None

    async def _upsert_edges(
        self,
        resolved_by_source: dict[str, list[tuple[dict, ResolvedCall]]],
        rel_path: str,
        node_embeddings: dict[str, list[float]],
    ) -> bool:
        """Upsert resolved call edges as their own documents (#13469)."""
        ids, embeddings, documents, metadatas = _build_edge_batch(
            resolved_by_source, rel_path, node_embeddings, self._source_id
        )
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
        """Load the per-file content-hash cache, discarding it on a version bump.

        #13508: a content hash answers "did this file change", never "did the
        thing that reads it change". Without this gate, bumping
        ``EXTRACTOR_VERSION`` would leave every unchanged file skipped and the
        graph permanently built by the old extractor.
        """
        if not self._cache_file.exists():
            return {}
        try:
            cached = json.loads(self._cache_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(cached, dict):
            return {}
        written_by = cached.pop(_CACHE_VERSION_KEY, None)
        if written_by != self._cache_version:
            logger.info(
                "code_indexer: hash cache was written by extractor/grammar version %s, now %s — "
                "re-extracting every file (#13508, #21316)",
                written_by,
                self._cache_version,
            )
            return {}
        return cached

    def _save_cache(self) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {**self._hash_cache, _CACHE_VERSION_KEY: self._cache_version}
            self._cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError as e:
            logger.warning("Could not save code index cache: %s", e)


def _git(root_dir: str, *args: str) -> str:
    """Run a read-only git command in *root_dir*; empty string on any failure.

    #13508: provenance must degrade to "unknown" rather than raise. A checkout
    without git, a detached worktree, or a missing binary all mean the same thing
    to a consumer — the commit could not be determined — and none of them should
    fail an index run that otherwise succeeded.
    """
    try:
        # #16218: the canonical call -- strict env scrub (no GIT_* reaches the child) and a bounded timeout.
        completed = run_git(["-C", root_dir, *args], timeout=_GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("code_indexer: git %s failed in %s: %s", args, root_dir, exc)
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _git_head_commit(root_dir: str) -> str:
    """Full SHA of *root_dir*'s HEAD, or "" when it cannot be determined."""
    return _git(root_dir, "rev-parse", "HEAD")


_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _provenance_comparable(provenance: "GraphProvenance", root_dir: str) -> bool:
    """False when the record cannot answer staleness for *root_dir*: another extractor, tree or unsafe commit id."""
    if not provenance.is_current_extractor:
        logger.info(
            "code_indexer: graph was built by extractor version %s, running %s — staleness unanswerable (#13508)",
            provenance.extractor_version,
            EXTRACTOR_VERSION,
        )
        return False
    if provenance.root_dir and provenance.root_dir != str(Path(root_dir).resolve()):
        return False
    # Validated before reaching a subprocess: this value came back out of the
    # store, and a commit id is the one untrusted string in this path.
    return bool(_SHA_RE.match(provenance.indexed_at_commit))


async def graph_commits_behind(collection: Any, root_dir: str, source_id: str) -> "int | None":
    """How many commits *root_dir*'s HEAD is ahead of *source_id*'s indexed commit.

    ``None`` means unanswerable, and it is deliberately returned in more cases
    than "no record":

    - the graph was built by a **different extractor version**, so a commit
      distance of 0 would read as "current" for a graph this build cannot trust;
    - the record describes a **different tree** than the one being asked about;
    - the recorded commit is **not in this history** — after a rebase or a
      force-push it is gone, and ``0`` would be the worst possible answer, since
      it reads as current for a graph built on a commit that no longer exists.

    ``0`` therefore means current, and only that. Answered without re-walking the
    repo: one ``rev-list --count``.
    """
    provenance = await load_graph_provenance(collection, source_id)
    if provenance is None or not provenance.indexed_at_commit:
        return None
    if not _provenance_comparable(provenance, root_dir):
        return None
    counted = await asyncio.to_thread(_git, root_dir, "rev-list", "--count", f"{provenance.indexed_at_commit}..HEAD")
    if not counted.isdigit():
        return None
    return int(counted)
