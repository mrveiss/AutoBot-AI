# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Dependency analysis endpoints
"""

import ast
import asyncio
import functools
import threading
from pathlib import Path
from typing import Dict, List, Set, Tuple

from fastapi import APIRouter, Depends

from api.codebase_analytics.task_routes import add_clear_stuck_route
from api.source_scope import (
    SourceIdQuery,
    cached_task_result,
    require_source_id,
    source_scoped_prefix,
)
from auth_middleware import get_current_user
from autobot_shared.code_graph import import_from_targets, module_path_from_rel_path, resolve_import_from_module
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.release_info import describe_analyzed_tree
from tasks.analytics_tasks import run_dependency_analysis
from utils.cancel_tokens import new_cancel_token, raise_if_cancelled, run_cancellable
from utils.celery_task_status import known_task_status_or_404, store_latest_task_id
from utils.io_executor import run_in_analytics_executor
from utils.last_analysis_results import AnalysisSection

from ..import_graph import find_import_loops, iter_import_statements, read_source_tree
from ..run_marker import read_rows_as_seen
from ..run_status import with_run_state
from ..storage import get_code_collection
from .shared import COMMON_THIRD_PARTY, STDLIB_MODULES, resolve_scan_root, source_python_files

logger = get_logger(__name__)

router = APIRouter()

DEPENDENCIES_TASK_PREFIX = "dep_task:"

# Combined set for fast lookup during import extraction (#1197)
_EXTERNAL_MODULES = STDLIB_MODULES | COMMON_THIRD_PARTY


def _importer_module_path(rel_path: str) -> str:
    """Dotted path of the importing file, hyphens normalised as in ``_build_module_index`` (#17583)."""
    return module_path_from_rel_path(rel_path).replace("-", "_")


def _reaches_top(node: ast.ImportFrom, module_path: str | None) -> bool:
    """A relative import that reaches exactly the top of the source, which the shared resolver refuses (#24541)."""
    return bool(node.level and module_path) and node.level == len(module_path.split("."))


def _from_targets(node: ast.ImportFrom, module_path: str | None) -> List[str]:
    """``import_from_targets``, also for a relative import that reaches the top of the source."""
    if not _reaches_top(node, module_path):
        return import_from_targets(node, module_path)
    return [node.module] if node.module else [a.name for a in node.names if a.name != "*"]


def _extract_imports_from_ast(tree: ast.AST, stdlib_modules: set, module_path: str | None = None) -> tuple:
    """Extract import names and external dependencies from AST (Issue #315).

    ``module_path`` is the importing file's dotted path; relative imports resolve
    against it, count as project-internal and never as external deps (#17583).
    """
    file_imports = []
    external_deps = {}

    for node, _at_load in iter_import_statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                module_name = alias.name.split(".")[0]
                file_imports.append(module_name)
                if module_name not in stdlib_modules:
                    external_deps[module_name] = external_deps.get(module_name, 0) + 1
        else:
            for target in _from_targets(node, module_path):
                module_name = target.split(".")[0]
                file_imports.append(target)
                if not node.level and module_name not in stdlib_modules:
                    external_deps[module_name] = external_deps.get(module_name, 0) + 1

    return list(set(file_imports)), external_deps


# =====================================================================
# Circular import detection pipeline (#1197)
# =====================================================================


def _extract_runtime_imports(tree: ast.AST, module_path: str | None = None) -> List[Tuple[str, bool]]:
    """Imports that run at module load, as ``(target, may_be_package_member)``.

    A deferred or ``TYPE_CHECKING`` import creates no load-time loop (#1197, #1210).
    ``from pkg import name`` targets ``pkg.name``, which may be a submodule or a name
    defined in ``pkg`` itself (#24473).
    """
    imports: Set[Tuple[str, bool]] = set()
    for node, at_load in iter_import_statements(tree):
        if not at_load:
            continue
        if isinstance(node, ast.Import):
            imports.update((a.name, False) for a in node.names if a.name.split(".")[0] not in _EXTERNAL_MODULES)
            continue
        top = _reaches_top(node, module_path)
        base = (node.module or "") if top else resolve_import_from_module(node, module_path)
        if base is None or (not node.level and base.split(".")[0] in _EXTERNAL_MODULES):
            continue
        names = [a.name for a in node.names if a.name != "*"]
        targets = [(f"{base}.{n}" if base else n, True) for n in names]
        imports.update(targets or ([(base, False)] if base else []))
    return list(imports)


def _build_module_index(modules: Dict[str, Dict]) -> Dict[str, str]:
    """Build module name -> file path lookup from scanned modules (#1197).

    Registers each file under its dotted module name (with and without
    the top-level directory prefix) for import resolution.
    """
    index: Dict[str, str] = {}
    for file_path in modules:
        path = Path(file_path)
        parts = list(path.parts)
        if not parts:
            continue

        if parts[-1] == "__init__.py":
            mod_parts = parts[:-1]
        else:
            mod_parts = parts[:-1] + [parts[-1].replace(".py", "")]

        if not mod_parts:
            continue

        # Normalize hyphens to underscores (filesystem vs import convention)
        norm_parts = [p.replace("-", "_") for p in mod_parts]

        # Full dotted path (e.g., autobot_backend.utils.resource_factory)
        index[".".join(norm_parts)] = file_path

        # Short path without top-level dir (e.g., utils.resource_factory)
        if len(norm_parts) > 1:
            short = ".".join(norm_parts[1:])
            if short not in index:
                index[short] = file_path

        # Bare stem for top-level modules only (e.g., llm_interface, config)
        if len(norm_parts) == 2:
            stem = norm_parts[-1]
            if stem not in index:
                index[stem] = file_path

    return index


def _own_roots(source: str, module_index: Dict[str, str]) -> List[str]:
    """Dotted folders an import of *source* is looked up in first, nearest first (#24473).

    The top folder, and every folder above the file that is not a package: a source holds
    several services with modules of the same name, each imported from its own root.
    """
    parts = [p.replace("-", "_") for p in Path(source).parts[:-1]]
    folders = [".".join(parts[:i]) for i in range(len(parts), 0, -1)]
    return [f for f in folders if "." not in f or not module_index.get(f, "").endswith("__init__.py")]


def _resolve_import(
    import_name: str, module_index: Dict[str, str], member_of_package: bool = False, source: str = ""
) -> str | None:
    """The project file an import of *source* loads, or ``None`` when it is not a file of the source.

    A missing dotted module is never credited to its package's ``__init__.py`` (#24473). With
    ``member_of_package``, the last part may be a name defined in the package itself.
    """
    names = [import_name]
    if member_of_package and "." in import_name:
        names.append(import_name.rsplit(".", 1)[0])
    for prefix in [f"{root}." for root in _own_roots(source, module_index)] + [""]:
        for name in names:
            if prefix + name in module_index:
                return module_index[prefix + name]
    return None


def _process_chromadb_metadata(metadata: dict, modules: Dict[str, Dict], seen_files: set) -> None:
    """Process a single metadata entry from ChromaDB (Issue #315: extracted).

    Updates modules dict and seen_files set in place.
    """
    file_path = metadata.get("file_path", "")
    if not file_path:
        return

    # Add new module if not seen
    if file_path not in seen_files:
        seen_files.add(file_path)
        modules[file_path] = {
            "path": file_path,
            "name": Path(file_path).stem,
            "package": str(Path(file_path).parent),
            "functions": 0,
            "classes": 0,
            "imports": [],
        }

    # Update counts based on type
    if file_path not in modules:
        return
    metadata_type = metadata.get("type")
    if metadata_type == "function":
        modules[file_path]["functions"] += 1
    elif metadata_type == "class":
        modules[file_path]["classes"] += 1


def _detect_circular_deps(runtime_rels: List[Dict], module_index: Dict[str, str]) -> Tuple[List[Dict], bool]:
    """Resolve the load-time imports to files and find the loops among them (#1197).

    Returns every loop found, and whether the search finished (#24473).
    """
    graph: Dict[str, Set[str]] = {}
    for rel in runtime_rels:
        source = rel["source"]
        target_path = _resolve_import(rel["target"], module_index, rel.get("member", False), source)
        if target_path and target_path != source:
            graph.setdefault(source, set()).add(target_path)

    return find_import_loops(graph, max_depth=5)


def _analyze_file_imports(
    py_file: Path,
    project_root: Path,
    modules: Dict[str, Dict],
    import_relationships: List[Dict],
    external_deps: Dict[str, int],
    runtime_rels: List[Dict],
) -> bool:
    """
    Analyze imports from a single Python file and update data structures.

    Issue #281: Extracted helper for file import analysis.
    Issue #1197: Also collects runtime-only imports for circular detection.

    Args:
        py_file: Python file to analyze
        project_root: Root directory of the project
        modules: Dict to update with module info
        import_relationships: List to update with import relationships
        external_deps: Dict to update with external dependency counts
        runtime_rels: List to update with runtime-only import edges

    Returns:
        Whether the file was read and parsed
    """
    rel_path = str(py_file.relative_to(project_root))
    if rel_path not in modules:
        modules[rel_path] = {
            "path": rel_path,
            "name": py_file.stem,
            "package": str(py_file.parent.relative_to(project_root)),
            "functions": 0,
            "classes": 0,
            "imports": [],
        }

    tree = read_source_tree(py_file)
    if tree is None:
        return False

    module_path = _importer_module_path(rel_path)
    file_imports, file_ext_deps = _extract_imports_from_ast(tree, STDLIB_MODULES, module_path)
    modules[rel_path]["imports"] = file_imports

    for pkg, count in file_ext_deps.items():
        external_deps[pkg] = external_deps.get(pkg, 0) + count

    # Create import relationships for graph visualization
    for imp in file_imports:
        import_relationships.append({"source": rel_path, "target": imp, "type": "import"})

    # Runtime-only imports for circular detection (#1197)
    for imp, member in _extract_runtime_imports(tree, module_path):
        runtime_rels.append({"source": rel_path, "target": imp, "member": member})
    return True


def _build_visualization_graph(
    modules: Dict[str, Dict],
    import_relationships: List[Dict],
    external_deps: Dict[str, int],
    circular: Tuple[List[Dict], bool],
    analyzed_tree: Dict[str, str | None],
    file_counts: Dict[str, int],
) -> Dict:
    """
    Build graph structure and response dict for visualization.

    Issue #281: Extracted helper for graph building.

    Args:
        modules: Module information dict
        import_relationships: List of import relationships
        external_deps: External dependency counts
        circular: Every loop found, and whether the search finished
        analyzed_tree: Which tree was scanned (#17583)
        file_counts: Python files found and read (#24473)

    Returns:
        Complete response dictionary
    """
    circular_deps, search_complete = circular
    nodes = []
    edges = []

    for path, info in modules.items():
        nodes.append(
            {
                "id": path,
                "name": info["name"],
                "package": info["package"],
                "type": "module",
                "functions": info["functions"],
                "classes": info["classes"],
                "import_count": len(info["imports"]),
            }
        )

    for rel in import_relationships:
        edges.append({"from": rel["source"], "to": rel["target"], "type": rel["type"]})

    # Sort external dependencies by usage
    sorted_external = [
        {"package": pkg, "usage_count": count}
        for pkg, count in sorted(external_deps.items(), key=lambda x: x[1], reverse=True)
    ]

    return {
        "status": "success",
        "dependency_data": {
            "analyzed_tree": analyzed_tree,
            "modules": list(modules.values()),
            "import_relationships": import_relationships[:1000],  # Limit for UI
            "graph": {"nodes": nodes[:500], "edges": edges[:2000]},
            "circular_dependencies": circular_deps[:50],
            "external_dependencies": sorted_external[:50],
            "summary": {
                "total_modules": len(modules),
                "total_import_relationships": len(import_relationships),
                "circular_dependency_count": len(circular_deps),
                "external_dependency_count": len(external_deps),
                "circular_dependency_search_complete": search_complete,
                **file_counts,
            },
        },
    }


def _graph_of_scan(
    runtime_rels: List[Dict],
    modules: Dict[str, Dict],
    import_relationships: List[Dict],
    external_deps: Dict[str, int],
    analyzed_tree: Dict[str, str | None],
    file_counts: Dict[str, int],
) -> Dict:
    """The answer built from a finished scan: the module index, the loops in it (#1197) and the graph."""
    circular = _detect_circular_deps(runtime_rels, _build_module_index(modules))
    return _build_visualization_graph(
        modules, import_relationships, external_deps, circular, analyzed_tree, file_counts
    )


async def _load_modules_from_chromadb(
    code_collection,
    modules: Dict[str, Dict],
    source_id: str,
) -> None:
    """Helper for get_dependencies. Load module map from ChromaDB. Ref: #1088.

    Issue #12330: Filter by source_id to prevent cross-project leakage; without
    it the query returns modules indexed for every registered source.

    Migration note (#12359): records indexed BEFORE this source-scoping fix
    landed have no ``source_id`` metadata field, so this filter silently
    drops them from the dependency graph rather than surfacing under the
    wrong project (fail-closed -- the safe direction). Those pre-scoping
    records don't reappear until their source is reindexed.
    """
    # #17758/#20513: no unscoped branch; a missing source is an error, not a skipped query.
    source_id = require_source_id(source_id, "dependency module query")
    try:
        type_filter = {"type": {"$in": ["function", "class"]}}
        where = {"$and": [type_filter, {"source_id": source_id}]}
        results = await read_rows_as_seen(code_collection, where)
        # #24541: the pass over every row blocks too, so it does not run on the event loop.
        await run_in_analytics_executor(_modules_from_rows, results.get("metadatas", []), modules)
        logger.info("Found %s modules in ChromaDB", len(modules))
    except Exception as chroma_error:
        logger.warning("ChromaDB query failed: %s", chroma_error)


def _modules_from_rows(rows, modules: Dict[str, Dict]) -> None:
    """Add the module of every stored row to *modules*."""
    seen_files: set = set()
    for metadata in rows:
        _process_chromadb_metadata(metadata, modules, seen_files)


async def _scan_filesystem_imports(
    project_root,
    modules: Dict[str, Dict],
    import_relationships: List[Dict],
    external_deps: Dict[str, int],
    runtime_rels: List[Dict],
) -> Tuple[Dict[str, str | None], Dict[str, int]]:
    """Helper for get_dependencies. Scan every Python file of the source for imports.

    Ref: #1088. Issue #1197: also collects runtime_rels for circular detection.
    Returns which tree was scanned (#17583) and how many files were found and read (#24473).
    """

    def _read_one(f: Path, token: threading.Event) -> bool:
        raise_if_cancelled(token, what="dependency scan")  # the caller has gone: stop here (#24473)
        return _analyze_file_imports(f, project_root, modules, import_relationships, external_deps, runtime_rels)

    def _scan(token: threading.Event) -> Dict[str, int]:
        python_files = source_python_files(project_root)
        # Source directories first (#1197): they take the short module names before tooling does
        _priority = {"autobot-backend", "autobot_shared"}
        python_files.sort(key=lambda f: 0 if _priority & set(f.parts) else 1)
        files_read = sum(_read_one(f, token) for f in python_files)
        return {"files_found": len(python_files), "files_read": files_read}

    token = new_cancel_token()
    file_counts = await run_cancellable(  # off the event loop (#358), stopped when abandoned
        None, functools.partial(_scan, token), operation="dependency_scan", cancel_token=token
    )
    return await asyncio.to_thread(describe_analyzed_tree, project_root), file_counts


@router.get("/analytics/dependencies")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_dependencies",
    error_code_prefix="CODEBASE",
)
@with_run_state
async def get_dependencies(
    source_id: SourceIdQuery,
):
    """
    Get file dependency analysis showing imports and module relationships.

    Issue #281: Refactored from 146 lines to use extracted helper methods.
    Issue #1088: Further refactored with _load_modules_from_chromadb and
    _scan_filesystem_imports helpers.
    Issue #12330: Scope the filesystem scan to the requested source's clone path
    so one project cannot see another's dependency graph.

    Returns:
    - modules: List of all modules/files in the codebase
    - imports: Import relationships (which file imports what)
    - dependency_graph: Graph structure for visualization
    - circular_dependencies: Detected circular import issues
    - external_dependencies: Third-party package dependencies
    """
    code_collection = await asyncio.to_thread(get_code_collection, source_id)
    modules: Dict[str, Dict] = {}
    import_relationships: List[Dict] = []
    external_deps: Dict[str, int] = {}
    runtime_rels: List[Dict] = []

    if code_collection:
        await _load_modules_from_chromadb(code_collection, modules, source_id=source_id)

    project_root = await resolve_scan_root(source_id)
    analyzed_tree, file_counts = await _scan_filesystem_imports(
        project_root,
        modules,
        import_relationships,
        external_deps,
        runtime_rels,
    )

    # #24541: index, loop search and graph are all CPU work over every file.
    graph = await asyncio.to_thread(
        _graph_of_scan, runtime_rels, modules, import_relationships, external_deps, analyzed_tree, file_counts
    )
    return {**graph, "source_id": source_id}


# ------------------------------------------------------------------
# Background task endpoints (#1304)
# ------------------------------------------------------------------


@router.get("/analytics/dependencies/cached")
@bounded(60.0)
async def get_cached_dependency_result(source_id: SourceIdQuery):
    """Return the latest completed dependency analysis result (#1540)."""
    return await cached_task_result(DEPENDENCIES_TASK_PREFIX, source_id, AnalysisSection.DEPENDENCIES)


@router.post("/analytics/dependencies/analyze")
@bounded(60.0)
async def start_dependency_analysis(source_id: SourceIdQuery):
    """Enqueue dependency analysis as a Celery task (GH#6505)."""
    result = run_dependency_analysis.delay(source_id)
    await store_latest_task_id(source_scoped_prefix(DEPENDENCIES_TASK_PREFIX, source_id), result.id)
    return {"task_id": result.id, "status": "pending"}


@router.get("/analytics/dependencies/status/{task_id}", dependencies=[Depends(get_current_user)])
@bounded(60.0)
async def get_dependency_status(task_id: str):
    """Get dependency analysis task status."""
    return known_task_status_or_404(task_id)


add_clear_stuck_route(router, "/analytics/dependencies/tasks/clear-stuck", name="clear_stuck_dep_tasks", bounded_s=60.0)
