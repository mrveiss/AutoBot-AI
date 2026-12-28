# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Function call graph analysis endpoints
"""

import ast
import asyncio
import json
import time
from pathlib import Path
from typing import Dict, List

import aiofiles
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.source_scope import SourceIdQuery
from autobot_shared.code_graph import compute_node_id, extract_dotted_callee, module_path_from_rel_path
from autobot_shared.code_graph import resolve_callee as _shared_resolve_callee
from autobot_shared.code_graph import resolve_import_from_module
from autobot_shared.env_utils import blank_to_none, env_float
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.ssot_config import config
from code_sources.source_access import resolve_scan_root
from constants.ttl_constants import TTL_5_MINUTES
from utils.io_executor import get_analytics_executor

from ..call_graph_summary import store_call_graph_summary
from .call_graph_shaping import build_connected_nodes as _build_connected_nodes
from .call_graph_shaping import build_orphaned_nodes as _build_orphaned_nodes
from .call_graph_shaping import calculate_metrics as _calculate_metrics
from .call_graph_shaping import deduplicate_edges as _deduplicate_edges
from .shared import COMMON_THIRD_PARTY, EXCLUDED_DIRS, STDLIB_MODULES, ImportContext

logger = get_logger(__name__)

CALL_GRAPH_CACHE_PREFIX = "codebase:call_graph:cache"  # Issue #711: call graph cache
CALL_GRAPH_CACHE_TTL = TTL_5_MINUTES


def _resolve_call_graph_max_files() -> int | None:
    """Max files a call-graph scan analyses; ``None`` means unlimited.

    Issue #13468: previously hardcoded to 300 with no comment, no config, and
    no acknowledgement in the response that the reported statistics covered
    8% of a 3,541-file backend. Configurable so a deployment that hits real
    scan latency/memory limits (#12341) can re-cap without a code change --
    but ``_build_call_graph_response`` reports ``files_scanned``/``files_total``/
    ``truncated`` regardless, so the numbers are honest either way.
    """
    raw = blank_to_none(config.misc.call_graph_max_files)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        logger.warning("AUTOBOT_CALL_GRAPH_MAX_FILES=%r is not an integer; scanning all files", raw)
        return None
    if value <= 0:
        logger.warning("AUTOBOT_CALL_GRAPH_MAX_FILES=%d must be positive; scanning all files", value)
        return None
    return value


#: Seconds the AST scan may run before it stops and reports what it covered
#: (#17651). A module constant from an env var rather than an SSOT field: the
#: sibling ``call_graph_max_files`` lives in SSOT, but ``ssot_config.py`` sits at
#: exactly its shrink-only size ceiling, and the rule is to split rather than
#: raise -- splitting a 3,300-line hub file is not a change this fix should
#: carry. ``chat_history/cache.py`` is the precedent the project names for an
#: env-var-backed module constant, and ``env_float`` is the crash-safe reader
#: the bare-cast guard exists to enforce.
#:
#: WHY 30. Half the *tightest* ``/api/`` gateway the repo ships -- 60s container
#: and user-template, 300s bare-metal (enumerated in ``call_graph_deadline_test.py``).
#: This route is ``@bounded(120.0)``, twice the tightest gateway. So a scan
#: between 60s and 120s returns **504 to the browser while the backend keeps
#: working**, and the route's own ``truncated`` reporting never reaches the
#: client. Half the gateway leaves room for response building and serialisation.
#:
#: WHY A DEADLINE RATHER THAN A FILE CAP. #13468 removed a hardcoded 300-file cap
#: because it "silently analysed 8% of a 3,541-file backend and reported the
#: result as repo-wide statistics" -- its objection was the SILENCE, not the cap:
#: *"nothing in the response says the result was truncated"*. A deadline keeps
#: that honesty, since ``files_scanned``/``files_total``/``truncated`` describe
#: exactly what was read, while bounding the work -- which a file count cannot
#: do, because the same count costs different time on different trees.
#:
#: Non-positive means unbounded, which is the pre-#17651 behaviour and will 504
#: on a large tree.
#: Indirection so a test can drive the scan clock. Patching ``time.monotonic``
#: itself is not an option: it is an attribute of the shared ``time`` module, so
#: asyncio's event loop reads the same counter and consumes the sequence a test
#: sets up -- which is how the first version of the deadline test measured 1
#: file where it expected 3.
_now = time.monotonic

CALL_GRAPH_SCAN_BUDGET_SECONDS: float | None = env_float("AUTOBOT_CALL_GRAPH_SCAN_BUDGET_SECONDS", 30.0)
if CALL_GRAPH_SCAN_BUDGET_SECONDS is not None and CALL_GRAPH_SCAN_BUDGET_SECONDS <= 0:
    CALL_GRAPH_SCAN_BUDGET_SECONDS = None

CALL_GRAPH_MAX_FILES = _resolve_call_graph_max_files()


def _get_cache_key(project_root: str) -> str:
    """
    Generate path-specific cache key.

    Issue #711: Include project root in cache key to prevent
    returning stale data when scanning different paths.

    Args:
        project_root: The root path being analyzed

    Returns:
        Cache key unique to this path
    """
    import hashlib

    path_hash = hashlib.md5(project_root.encode(), usedforsecurity=False).hexdigest()[:12]
    return f"{CALL_GRAPH_CACHE_PREFIX}:{path_hash}"


router = APIRouter()


# =============================================================================
# Helper Functions for get_call_graph (Issue #281)
# =============================================================================

# Builtin functions to exclude from call graph
BUILTIN_FUNCS = {
    "print",
    "len",
    "range",
    "str",
    "int",
    "float",
    "list",
    "dict",
    "set",
    "tuple",
    "bool",
    "type",
    "isinstance",
    "hasattr",
    "getattr",
    "setattr",
    "open",
    "sorted",
    "enumerate",
    "zip",
    "map",
    "filter",
    "any",
    "all",
    "min",
    "max",
    "sum",
    "abs",
    "round",
    "format",
    "input",
    "super",
}


async def _get_python_files(project_root) -> List:
    """Get filtered list of Python files for analysis.

    Issue #281: extracted.
    Issue #1341: Uses dedicated analytics executor to prevent
    default thread pool contention during indexing.
    """
    loop = asyncio.get_running_loop()
    python_files = await loop.run_in_executor(
        get_analytics_executor(),
        lambda: list(project_root.rglob("*.py")),
    )
    # Root-relative: a project root that itself lives under a skipped name (a
    # worktree checkout) must not exclude every file (#13602).
    return [f for f in python_files if EXCLUDED_DIRS.isdisjoint(f.relative_to(project_root).parts)]


def _get_decorator_name(decorator) -> str:
    """
    Extract decorator name from AST node.

    Issue #665: Extracted from _create_function_visitor to reduce function length.

    Args:
        decorator: AST node representing a decorator

    Returns:
        Name of the decorator or "unknown" if cannot be determined
    """
    if isinstance(decorator, ast.Name):
        return decorator.id
    if isinstance(decorator, ast.Attribute):
        return decorator.attr
    if isinstance(decorator, ast.Call):
        func = decorator.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
    return "unknown"


def _extract_callee_name(node) -> str | None:
    """
    Extract callee name from Call AST node.

    Issue #665: Extracted from visit_Call to reduce nested class method size.

    Args:
        node: ast.Call node

    Returns:
        Callee name string or None if cannot be determined
    """
    if isinstance(node.func, ast.Name):
        return node.func.id
    elif isinstance(node.func, ast.Attribute):
        return node.func.attr  # bare: the dotted form would break resolution -- see extract_dotted_callee (#13492)
    return None


def _build_call_edge(
    caller_func: str,
    callee_name: str,
    callee_id: str | None,
    line: int,
) -> Dict:
    """
    Build call edge dictionary.

    Issue #665: Extracted from visit_Call to reduce nested class method size.

    Args:
        caller_func: ID of the calling function
        callee_name: Name of the called function
        callee_id: Resolved ID of callee or None
        line: Line number of the call

    Returns:
        Call edge dictionary
    """
    return {
        "from": caller_func,
        "to": callee_id or callee_name,
        "to_name": callee_name,
        "resolved": callee_id is not None,
        "line": line,
    }


def _resolve_callee_id(
    callee_name: str,
    module_path: str,
    current_class: str,
    functions: Dict,
    import_context: ImportContext | None = None,
    dotted_name: str | None = None,
) -> tuple[str | None, bool]:
    """Resolve a callee name to its full function ID.

    Module-local, class-local and import-context resolution are delegated to
    the canonical resolver in ``autobot_shared/code_graph/`` (#13470), the same
    one ``services/knowledge/code_indexer.py`` uses, so this module keeps no
    copy. ``functions`` (id -> info) is passed straight through as its
    ``known_ids``: dict membership checks by key, so that is not a behaviour
    change. ``dotted_name`` carries the receiver, which the AST path did not
    previously supply (#13492).

    ``dotted_name`` is the full call text, e.g. ``requests.get``. Returns
    ``(resolved_id, is_external)``, where ``is_external=True`` is a KNOWN
    non-resolution and is distinct from an unresolved ``(None, False)``.
    """
    # Order is the point (#13492). Cases in call_graph_resolution_test.py.
    dotted = dotted_name or callee_name
    base = dotted.split(".")[0] if dotted and "." in dotted else None

    # 1. explicit import wins (alias included)
    if base and import_context and import_context.is_external(base):
        return None, True

    # 2. normal local resolution
    resolved_id, is_external = _shared_resolve_callee(
        callee_name, module_path, current_class, functions, import_context
    )
    if resolved_id or is_external:
        return resolved_id, is_external

    # 3. receiver names a LOCAL class -- resolve_callee never uses the receiver
    if base and (receiver_local := f"{module_path}.{base}.{callee_name}") in functions:
        return receiver_local, False

    # 4. raw-name fallback last
    if base and (base in STDLIB_MODULES or base in COMMON_THIRD_PARTY):
        return None, True

    return None, False


def _build_function_info(
    node,
    func_id: str,
    full_name: str,
    file_path: str,
    module_path: str,
    current_class: str,
) -> Dict:
    """
    Build function information dictionary from AST node.

    Issue #665: Extracted from _create_function_visitor to reduce function length.

    Args:
        node: AST function definition node
        func_id: Full function identifier
        full_name: Display name of the function
        file_path: Source file path
        module_path: Module path
        current_class: Current class context (or None)

    Returns:
        Dictionary containing function metadata
    """
    return {
        "id": func_id,
        "name": node.name,
        "full_name": full_name,
        "file": file_path,
        "module": module_path,
        "class": current_class,
        "line": node.lineno,
        "is_async": isinstance(node, ast.AsyncFunctionDef),
        "args": len(node.args.args),
        "decorators": [_get_decorator_name(d) for d in node.decorator_list],
    }


def _compute_func_identity(node_name: str, module_path: str, current_class: str | None) -> tuple:
    """
    Compute function ID and full display name.

    Issue #665: Extracted from _create_function_visitor._process_function
    to reduce nested class method size.
    Issue #13470: The id itself now comes from the canonical
    autobot_shared.code_graph.compute_node_id — this was the "richer" of the
    two node-identity schemes in the codebase, so it became the shared one
    rather than being duplicated here.

    Args:
        node_name: Name of the function node
        module_path: Module path
        current_class: Current class context (or None)

    Returns:
        Tuple of (func_id, full_name)
    """
    func_id = compute_node_id(node_name, module_path, parent_class=current_class)
    full_name = f"{current_class}.{node_name}" if current_class else node_name
    return func_id, full_name


def _extract_import_context(tree: ast.AST, module_path: str | None = None) -> ImportContext:
    """Import map for cross-module resolution (#713); relative imports resolve against ``module_path`` (#17583)."""
    ctx = ImportContext()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                ctx.add_import(module=alias.name, name=None, alias=alias.asname)
        elif isinstance(node, ast.ImportFrom) and (module := resolve_import_from_module(node, module_path)):
            for alias in node.names:
                if alias.name == "*":
                    # Star import - can't track specific names
                    continue
                ctx.add_import(module=module, name=alias.name, alias=alias.asname, internal=bool(node.level))

    return ctx


class FunctionCallVisitor(ast.NodeVisitor):
    """
    AST visitor to extract function definitions and calls.

    Issue #713: Refactored to module level for reduced function length.
    Uses constructor injection for data collections instead of closure.
    """

    def __init__(
        self,
        file_path: str,
        module_path: str,
        functions: Dict,
        call_edges: List,
        external_calls: List | None = None,
        import_context: ImportContext | None = None,
    ):
        """Initialize visitor with file path, module context, and data stores."""
        self.file_path = file_path
        self.module_path = module_path
        self.functions = functions
        self.call_edges = call_edges
        self.external_calls = external_calls
        self.import_context = import_context
        self.current_class = None
        self.current_function = None
        self.function_stack = []

    def visit_ClassDef(self, node):
        """Visit class definition and track current class context."""
        old_class = self.current_class
        self.current_class = node.name
        self.generic_visit(node)
        self.current_class = old_class

    def visit_FunctionDef(self, node):
        """Visit synchronous function definition."""
        self._process_function(node)

    def visit_AsyncFunctionDef(self, node):
        """Visit asynchronous function definition."""
        self._process_function(node)

    def _process_function(self, node):
        """Process function node and register it with its call relationships."""
        func_id, full_name = _compute_func_identity(node.name, self.module_path, self.current_class)
        self.functions[func_id] = _build_function_info(
            node,
            func_id,
            full_name,
            self.file_path,
            self.module_path,
            self.current_class,
        )

        old_function = self.current_function
        self.current_function = func_id
        self.function_stack.append(func_id)
        self.generic_visit(node)
        self.function_stack.pop() if self.function_stack else None
        self.current_function = old_function

    def visit_Call(self, node):
        """Visit function call and record caller-callee relationship."""
        if not self.current_function:
            self.generic_visit(node)
            return

        callee_name = _extract_callee_name(node)
        if callee_name and callee_name not in BUILTIN_FUNCS:
            self._record_call(callee_name, node.lineno, extract_dotted_callee(node))

        self.generic_visit(node)

    def _record_call(self, callee_name: str, line: int, dotted_name: str | None = None):
        """Record a call edge (#713). ``dotted_name`` decides externality only (#13492)."""
        callee_id, is_external = _resolve_callee_id(
            callee_name,
            self.module_path,
            self.current_class,
            self.functions,
            self.import_context,
            dotted_name=dotted_name,
        )

        if is_external and self.external_calls is not None:
            self.external_calls.append(
                {
                    "from": self.current_function,
                    "to_name": dotted_name or callee_name,  # dotted: "loads" collides (#13492)
                    "line": line,
                }
            )
        else:
            self.call_edges.append(_build_call_edge(self.current_function, callee_name, callee_id, line))


# =============================================================================
# API Endpoint
# =============================================================================


async def get_cached_call_graph(project_root: str) -> dict | None:
    """
    Get cached call graph from Redis.

    Issue #711: Cache call graph for 5 minutes to improve load times.
    Cache key is path-specific to handle different scan paths. Returns the cached
    graph for ``project_root``, or None if not cached/expired.
    """
    try:
        cache_key = _get_cache_key(project_root)
        redis_client = get_redis_client(async_client=False, database="cache")
        cached = redis_client.get(cache_key)
        if cached:
            logger.debug("Call graph cache hit for path: %s", project_root)
            return json.loads(cached)
    except Exception as e:
        logger.debug("Cache read error (non-critical): %s", e)
    return None


async def _set_cached_call_graph(project_root: str, data: dict) -> None:
    """
    Cache call graph in Redis.

    Issue #711: Cache for 5 minutes (300 seconds).
    Cache key is path-specific to handle different scan paths.

    Args:
        project_root: The root path being analyzed
        data: Call graph response data to cache
    """
    try:
        cache_key = _get_cache_key(project_root)
        redis_client = get_redis_client(async_client=False, database="cache")
        redis_client.setex(cache_key, CALL_GRAPH_CACHE_TTL, json.dumps(data))
        logger.debug(
            "Call graph cached for %d seconds (path: %s)",
            CALL_GRAPH_CACHE_TTL,
            project_root,
        )
    except Exception as e:
        logger.debug("Cache write error (non-critical): %s", e)


async def _analyze_python_files(
    python_files: List[Path],
    project_root: Path,
    functions: Dict[str, Dict],
    call_edges: List[Dict],
    external_calls: List[Dict] | None = None,
    deadline: float | None = None,
) -> int:
    """Analyze Python files and populate functions/call_edges.

    Issue #665: Extracted from get_call_graph to reduce function length.
    Issue #713: Added import context extraction for cross-module resolution.
    Issue #13470: module_path now comes from the canonical
    module_path_from_rel_path (identical output for .py files; shared with
    services/knowledge/code_indexer.py).
    Issue #13468: no longer slices to 300 files internally -- the caller
    (``get_call_graph``) decides how much of ``python_files`` to pass in, so
    it can report the true ``files_scanned``/``files_total`` split.

    Issue #17651: stops at ``deadline`` (a ``time.monotonic()`` value) and
    RETURNS the number of files actually analysed, so the caller's
    ``files_scanned`` is what was read rather than what was offered. The check
    is per file and before the read, so the overshoot is bounded by one file's
    parse rather than by the rest of the tree.

    Returns:
        Count of files analysed -- less than ``len(python_files)`` when the
        deadline stopped the scan early.
    """
    analysed = 0
    for py_file in python_files:
        if deadline is not None and _now() >= deadline:
            logger.info(
                "Call-graph scan stopped at its %.0fs budget after %d of %d files; "
                "the response reports the covered scope (#17651)",
                CALL_GRAPH_SCAN_BUDGET_SECONDS or 0.0,
                analysed,
                len(python_files),
            )
            break
        try:
            rel_path = str(py_file.relative_to(project_root))
            module_path = module_path_from_rel_path(rel_path)
            try:
                async with aiofiles.open(py_file, "r", encoding="utf-8") as f:
                    content = await f.read()
            except OSError as e:
                logger.debug("Failed to read file for call graph %s: %s", py_file, e)
                continue
            tree = ast.parse(content)
            # Issue #713: Extract import context for cross-module resolution
            import_context = _extract_import_context(tree, module_path)
            visitor = FunctionCallVisitor(
                file_path=rel_path,
                module_path=module_path,
                functions=functions,
                call_edges=call_edges,
                external_calls=external_calls,
                import_context=import_context,
            )
            visitor.visit(tree)
            analysed += 1
        except Exception as e:
            logger.debug("Could not analyze %s: %s", py_file, e)
    return analysed


def _build_call_graph_response(
    functions: Dict,
    nodes: List,
    orphaned_nodes: List,
    unique_edges: List,
    top_callers: List,
    top_called: List,
    external_calls_count: int = 0,
    files_scanned: int = 0,
    files_total: int = 0,
) -> dict:
    """Build call graph response dictionary.

    Issue #665: Extracted from get_call_graph to reduce function length.
    Issue #713: Added external_calls_count to show filtered library calls.
    Issue #13468: ``summary`` now states ``files_scanned``/``files_total``/
    ``truncated`` -- every other statistic in ``summary`` describes exactly
    ``files_scanned`` files, never silently the whole repo. The node/edge/
    orphan lists are still capped at 500/2000/500 for response size, but that
    cap is now disclosed via matching ``*_total``/``*_truncated`` fields
    rather than silently dropping entries.
    """
    resolved_count = len([e for e in unique_edges if e["resolved"]])
    unresolved_count = len([e for e in unique_edges if not e["resolved"]])

    return {
        "status": "success",
        "call_graph": {
            "nodes": nodes[:500],
            "nodes_total": len(nodes),
            "nodes_truncated": len(nodes) > 500,
            "edges": unique_edges[:2000],
            "edges_total": len(unique_edges),
            "edges_truncated": len(unique_edges) > 2000,
        },
        "orphaned_functions": orphaned_nodes[:500],
        "orphaned_functions_total": len(orphaned_nodes),
        "orphaned_functions_truncated": len(orphaned_nodes) > 500,
        "summary": {
            "total_functions": len(functions),
            "connected_functions": len(nodes),
            "orphaned_functions": len(orphaned_nodes),
            "total_call_relationships": len(unique_edges),
            "resolved_calls": resolved_count,
            "unresolved_calls": unresolved_count,
            # Issue #713: New metrics for external calls
            "external_library_calls": external_calls_count,
            "resolution_rate": round(resolved_count / max(resolved_count + unresolved_count, 1) * 100, 1),
            "top_callers": top_callers,
            "most_called": top_called,
            # Issue #13468: scope of the above. Either bound can stop the walk --
            # AUTOBOT_CALL_GRAPH_MAX_FILES (unset by default) or, since #17651, the
            # 30s deadline -- so truncated is now reachable on a default config.
            "files_scanned": files_scanned,
            "files_total": files_total,
            "truncated": files_scanned < files_total,
        },
        "from_cache": False,
    }


@router.get("/analytics/call-graph")
@bounded(120.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_call_graph",
    error_code_prefix="CODEBASE",
)
async def get_call_graph(
    source_id: SourceIdQuery,
    refresh: bool = Query(False, description="Force refresh, bypass cache"),
):
    """Get function call graph.

    Issue #281/#665/#711: Refactored with caching.
    Issue #713: Enhanced with import-aware cross-module resolution.
    Issue #12330: Scope the scan to the requested source's clone path so one
    project cannot see another's call graph. The cache key is derived from the
    resolved root (path-hashed) so each source keeps a distinct cache entry.
    Issue #13468: scans every file by default (previously hardcoded to the
    first 300 while reporting summary statistics as if they were repo-wide).
    Configurable back down via AUTOBOT_CALL_GRAPH_MAX_FILES for a deployment
    that needs to bound scan cost; either way the response states exactly
    how many files it covers.
    """
    project_root = await resolve_scan_root(source_id)

    if not refresh:
        cached_data = await get_cached_call_graph(str(project_root))
        if cached_data:
            await store_call_graph_summary(source_id, cached_data)  # #20945: graphs cached before the summary existed
            return JSONResponse({**cached_data, "from_cache": True, "source_id": source_id})

    python_files = await _get_python_files(project_root)
    files_total = len(python_files)
    scanned_files = python_files if CALL_GRAPH_MAX_FILES is None else python_files[:CALL_GRAPH_MAX_FILES]

    functions: Dict[str, Dict] = {}
    call_edges: List[Dict] = []
    external_calls: List[Dict] = []  # Issue #713: Track external library calls

    # #17651: files_scanned is what the scan ACTUALLY read, not what it was
    # offered. Both bounds report through it -- the optional file cap narrows
    # `scanned_files`, the time budget stops the loop early -- so `truncated`
    # stays honest whichever one fired, or neither.
    deadline = None if CALL_GRAPH_SCAN_BUDGET_SECONDS is None else time.monotonic() + CALL_GRAPH_SCAN_BUDGET_SECONDS
    files_scanned = await _analyze_python_files(
        scanned_files, project_root, functions, call_edges, external_calls, deadline=deadline
    )

    nodes = _build_connected_nodes(functions, call_edges)
    orphaned_nodes = _build_orphaned_nodes(functions, call_edges)
    unique_edges = _deduplicate_edges(call_edges)
    top_callers, top_called = _calculate_metrics(unique_edges)

    response_data = _build_call_graph_response(
        functions,
        nodes,
        orphaned_nodes,
        unique_edges,
        top_callers,
        top_called,
        external_calls_count=len(external_calls),  # Issue #713
        files_scanned=files_scanned,
        files_total=files_total,
    )
    await _set_cached_call_graph(str(project_root), response_data)
    await store_call_graph_summary(source_id, response_data)  # #20945: outlives the 5-minute cache

    return JSONResponse({**response_data, "source_id": source_id})
