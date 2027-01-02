# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Import tree visualization endpoints
"""

import ast
import asyncio
import functools
import json
import threading
from pathlib import Path
from typing import Dict, List, Tuple

from fastapi import APIRouter, Depends

from api.codebase_analytics.task_routes import add_clear_stuck_route
from api.source_scope import (
    SourceIdQuery,
    cached_task_result,
    require_source_id,
    source_scoped_prefix,
)
from auth_middleware import get_current_user
from autobot_shared.code_graph import module_path_from_rel_path
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from autobot_shared.logging_manager import get_logger
from tasks.analytics_tasks import run_import_tree_analysis
from utils.cancel_tokens import new_cancel_token, raise_if_cancelled, run_cancellable
from utils.celery_task_status import known_task_status_or_404, store_latest_task_id
from utils.last_analysis_results import AnalysisSection

from ..import_graph import iter_import_statements, read_source_tree
from ..run_marker import read_rows_as_seen
from ..run_status import with_run_state
from ..storage import get_code_collection
from .shared import (
    COMMON_THIRD_PARTY,
    INTERNAL_MODULE_PREFIXES,
    STDLIB_MODULES,
    resolve_scan_root,
    source_python_files,
    trigger_auto_index_if_unindexed,
)

logger = get_logger(__name__)

router = APIRouter()

_REDIS_PREFIX = "import_task:"

# Files of a live-walk tree that are sent back, most connected first: the page draws one node each.
# Every file is read; the summary says how many there are (#24473).
_LISTED_FILES = 500


def _register_short_names(module_to_file: Dict[str, str], module_path: str, rel_path: str) -> None:
    """Map every dotted suffix of *module_path* to *rel_path* unless already taken."""
    parts = module_path.split(".")
    for i in range(len(parts)):
        module_to_file.setdefault(".".join(parts[i:]), rel_path)


def _build_module_to_file_mapping_from_paths(rel_paths: List[str]) -> Dict[str, str]:
    """Build module path to file path mapping from relative path strings.

    Issue #315: original extraction. Issue #12364: split out the pure
    string-manipulation core so the indexed-store path (which only has
    relative path strings, not filesystem ``Path`` objects) can reuse it.
    """
    module_to_file: Dict[str, str] = {}

    for rel_path in rel_paths:
        try:
            module_path = rel_path.replace("/", ".").replace(".py", "")
            module_to_file[module_path] = rel_path
            _register_short_names(module_to_file, module_path, rel_path)
            if module_path.endswith(".__init__"):
                # A package is also reachable by its own dotted name (#17583).
                package = module_path.removesuffix(".__init__")
                # #24541: directly, so a nested file registered as its suffix never shadows the package.
                module_to_file[package] = rel_path
                _register_short_names(module_to_file, package, rel_path)
        except Exception:
            continue

    return module_to_file


def _build_module_to_file_mapping(python_files: List[Path], project_root: Path) -> Dict[str, str]:
    """Build module path to file path mapping from filesystem paths (Issue #315).

    Live-walk fallback only (#12364) -- resolves each Path to a relative
    string then delegates to the shared string-based mapper.
    """
    rel_paths: List[str] = []
    for py_file in python_files:
        try:
            rel_paths.append(str(py_file.relative_to(project_root)))
        except Exception:
            continue
    return _build_module_to_file_mapping_from_paths(rel_paths)


def _is_library(name: str, module_to_file: Dict[str, str]) -> bool:
    """A standard-library name, or a third-party one the source holds no module of at its top (#24541)."""
    if name in STDLIB_MODULES:
        return True
    return name in COMMON_THIRD_PARTY and module_to_file.get(name) not in (f"{name}.py", f"{name}/__init__.py")


def _in_package(package_file: str, name: str, module_to_file: Dict[str, str]) -> str | None:
    """The full dotted name of *name* when it lies directly in the folder of *package_file* (#24541).

    A source with several roots imports a package by a short name, so the submodule's file does not sit
    at the imported path itself.
    """
    if not package_file.endswith("/__init__.py"):
        return None
    folder = package_file.removesuffix("/__init__.py")
    full = f"{folder.replace('/', '.')}.{name}"
    return full if module_to_file.get(full) in (f"{folder}/{name}.py", f"{folder}/{name}/__init__.py") else None


def _from_target(level: int, module: str, name: str, rel_path: str, module_to_file: Dict[str, str]) -> str | None:
    """The module ``from <level dots><module> import name`` loads in *rel_path*.

    The submodule ``name`` when the source holds it, else the module itself (#17583, #24541). A relative
    import may reach the top of the source. ``None`` when it reaches above it.
    """
    base = module
    if level:
        parts = module_path_from_rel_path(rel_path).split(".")
        if level > len(parts):
            return None
        base = ".".join(parts[: len(parts) - level] + ([module] if module else []))
    dotted = f"{base}.{name}" if base else name
    library = not level and _is_library(base.split(".")[0], module_to_file)
    # #24541: the file itself, or one inside the package *base* resolves to; never one elsewhere that only
    # ends in the same names.
    if name != "*" and not library:
        path = dotted.replace(".", "/")
        if module_to_file.get(dotted) in (f"{path}.py", f"{path}/__init__.py"):
            return dotted
        if inside := _in_package(module_to_file.get(base, ""), name, module_to_file):
            return inside
    if base:
        return base
    return "__init__" if module_to_file.get("__init__") == "__init__.py" else None


def _stored_target(entry: str, rel_path: str, module_to_file: Dict[str, str]) -> str | None:
    """One stored import: ``..pkg.mod:name`` for a from-import, else a module name.

    A row indexed before #24541 holds module names only and is read as it was.
    """
    source, colon, name = entry.partition(":")
    if not colon:
        return entry
    module = source.lstrip(".")
    return _from_target(len(source) - len(module), module, name, rel_path, module_to_file)


def _process_import_node(
    module_name: str, module_to_file: Dict[str, str], relative: bool = False
) -> Tuple[Dict, str | None]:
    """Process a single import and return import info and target file (Issue #315).

    ``relative``: it came from a relative import, so it is never a library (#24541).
    """
    base_module = module_name.split(".")[0]
    is_external = base_module in STDLIB_MODULES or base_module not in INTERNAL_MODULE_PREFIXES
    # A bare ``import types`` or ``import redis`` is the library, not a file that ends in that name.
    if not relative and _is_library(module_name, module_to_file):
        return {"module": module_name, "file": None, "is_external": True}, None
    target_file = module_to_file.get(module_name)

    import_info = {
        "module": module_name,
        "file": target_file,
        "is_external": not relative and is_external and target_file is None,
    }
    return import_info, target_file


def _add_imported_by_relation(
    file_imported_by: Dict[str, List[Dict]],
    target_file: str,
    source_file: str,
    module_name: str,
) -> None:
    """Add imported_by relationship (Issue #315)."""
    if target_file and target_file != source_file:
        if target_file not in file_imported_by:
            file_imported_by[target_file] = []
        file_imported_by[target_file].append(
            {
                "file": source_file,
                "module": module_name,
            }
        )


def _extract_imports_from_ast(
    node: ast.AST,
    module_to_file: Dict[str, str],
    rel_path: str,
    file_imports: Dict[str, List[Dict]],
    file_imported_by: Dict[str, List[Dict]],
) -> None:
    """Extract import info from AST node (Issue #315)."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            import_info, target_file = _process_import_node(alias.name, module_to_file)
            file_imports[rel_path].append(import_info)
            _add_imported_by_relation(file_imported_by, target_file, rel_path, alias.name)

    elif isinstance(node, ast.ImportFrom):
        # Level-aware (#17583): a relative import resolves against this file's own package.
        targets = [
            _from_target(node.level, node.module or "", alias.name, rel_path, module_to_file) for alias in node.names
        ]
        for target in dict.fromkeys(filter(None, targets)):
            import_info, target_file = _process_import_node(target, module_to_file, relative=node.level > 0)
            file_imports[rel_path].append(import_info)
            _add_imported_by_relation(file_imported_by, target_file, rel_path, target)


def _deduplicate_imports(imports: List[Dict]) -> List[Dict]:
    """Deduplicate imports by module name (Issue #315)."""
    seen_modules = set()
    unique_imports = []
    for imp in imports:
        if imp["module"] not in seen_modules:
            seen_modules.add(imp["module"])
            unique_imports.append(imp)
    return unique_imports


async def _load_import_tree_from_index(
    source_id: str,
) -> Tuple[Dict[str, List[Dict]], Dict[str, List[Dict]]] | None:
    """Build the bidirectional import tree from indexed ChromaDB "import" docs.

    Issue #12364: Primary data path. Returns ``None`` when the index has no
    import documents for this source (unindexed / mid-index) so the caller
    can fall back to the live filesystem walk instead of returning an empty
    tree for a source that simply hasn't been indexed yet.
    """
    code_collection = await asyncio.to_thread(get_code_collection, source_id)
    if not code_collection:
        return None

    # #17758/#20513: no unscoped branch; a missing source is an error, not "no data".
    source_id = require_source_id(source_id, "import-tree index query")
    where = {"$and": [{"type": "import"}, {"source_id": source_id}]}
    results = await read_rows_as_seen(code_collection, where)
    metadatas = results.get("metadatas", [])
    if not metadatas:
        return None

    raw_imports: Dict[str, List[str]] = {}
    for metadata in metadatas:
        file_path = metadata.get("file_path")
        if not file_path:
            continue
        try:
            raw_imports[file_path] = json.loads(metadata.get("imports") or "[]")
        except (json.JSONDecodeError, TypeError):
            raw_imports[file_path] = []

    module_to_file = _build_module_to_file_mapping_from_paths(list(raw_imports.keys()))

    file_imports: Dict[str, List[Dict]] = {}
    file_imported_by: Dict[str, List[Dict]] = {}
    for rel_path, imports in raw_imports.items():
        file_imports[rel_path] = []
        targets = [(_stored_target(entry, rel_path, module_to_file), entry.startswith(".")) for entry in imports]
        for module_name, relative in dict.fromkeys(t for t in targets if t[0]):
            import_info, target_file = _process_import_node(module_name, module_to_file, relative)
            file_imports[rel_path].append(import_info)
            _add_imported_by_relation(file_imported_by, target_file, rel_path, module_name)

    return file_imports, file_imported_by


def _scan_import_files(
    project_root: Path, cancel_token: threading.Event | None = None
) -> Tuple[Dict[str, List[Dict]], Dict[str, List[Dict]], int]:
    """Read every Python file under *project_root*. Blocking: call it in a thread.

    Returns what each file imports, what imports it, and how many files were read (#24473).
    """
    python_files = source_python_files(project_root)
    module_to_file = _build_module_to_file_mapping(python_files, project_root)
    file_imports: Dict[str, List[Dict]] = {}
    file_imported_by: Dict[str, List[Dict]] = {}
    files_read = 0
    for f in python_files:
        raise_if_cancelled(cancel_token, what="import tree scan")  # the caller has gone: stop here (#24473)
        files_read += _analyze_file_imports(f, project_root, module_to_file, file_imports, file_imported_by)
    return file_imports, file_imported_by, files_read


def _import_tree_result(
    file_imports: Dict[str, List[Dict]], file_imported_by: Dict[str, List[Dict]], files_read: int
) -> Dict:
    """The tree of a live walk: a summary over every file, and the most connected files listed."""
    import_tree = _build_import_tree(file_imports, file_imported_by)
    summary = {**_build_summary(import_tree), "files_read": files_read}
    return {"import_tree": import_tree[:_LISTED_FILES], "summary": summary}


async def _scan_import_tree_live(source_id: str) -> Tuple[Dict[str, List[Dict]], Dict[str, List[Dict]], int]:
    """Live filesystem walk (fallback path, #12364).

    Used only when the indexed store has no import data yet for this
    source -- e.g. a freshly-registered source whose background index job
    (triggered by ``trigger_auto_index_if_unindexed``) hasn't completed. Not
    deleted per the no-code-deletion policy: this is the graceful-degradation
    path, not dead code.
    """
    project_root = await resolve_scan_root(source_id)
    token = new_cancel_token()
    return await run_cancellable(  # off the event loop (#358), stopped when abandoned
        None,
        functools.partial(_scan_import_files, project_root, token),
        operation="import_tree_scan",
        cancel_token=token,
    )


@router.get("/analytics/import-tree")
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_import_tree",
    error_code_prefix="CODEBASE",
)
@with_run_state
async def get_import_tree(
    source_id: SourceIdQuery,
):
    """
    Get bidirectional file import relationships for tree visualization.

    Returns for each file:
    - imports: What this file imports (modules/files)
    - imported_by: What files import this file

    This enables bidirectional navigation in the import tree UI.
    (Issue #315 - refactored to reduce nesting)
    Issue #12330: Scope the scan to the requested source's clone path so one
    project cannot see another's import tree.
    Issue #12364: Reads from the indexed store first (single source of truth,
    sub-second); falls back to the live filesystem walk -- and kicks off a
    background index job -- only when the index has no data for this source.
    """
    indexed = await _load_import_tree_from_index(source_id)
    if indexed is not None:
        import_tree = _build_import_tree(*indexed)
        result = {"import_tree": import_tree, "summary": _build_summary(import_tree)}
        storage_type = "chromadb"
    else:
        logger.info(
            "Import-tree index empty for source %s -- falling back to live walk (#12364)",
            source_id,
        )
        await trigger_auto_index_if_unindexed(source_id)
        result = _import_tree_result(*await _scan_import_tree_live(source_id))
        storage_type = "live_walk"

    return {"status": "success", "source_id": source_id, **result, "storage_type": storage_type}


def _analyze_file_imports(
    py_file: Path,
    project_root: Path,
    module_to_file: Dict[str, str],
    file_imports: Dict[str, List[Dict]],
    file_imported_by: Dict[str, List[Dict]],
) -> bool:
    """Analyze imports for a single file (Issue #315). Returns whether it was read and parsed."""
    try:
        rel_path = str(py_file.relative_to(project_root))
        file_imports[rel_path] = []

        tree = read_source_tree(py_file)
        if tree is None:
            return False

        for node, _at_load in iter_import_statements(tree):
            _extract_imports_from_ast(node, module_to_file, rel_path, file_imports, file_imported_by)
        return True

    except Exception as e:
        logger.debug("Could not analyze %s: %s", py_file, e)
        return False


def _build_import_tree(
    file_imports: Dict[str, List[Dict]],
    file_imported_by: Dict[str, List[Dict]],
) -> List[Dict]:
    """Build import tree from collected data (Issue #315)."""
    import_tree = []
    all_files = set(file_imports.keys()) | set(file_imported_by.keys())

    for file_path in sorted(all_files):
        imports = file_imports.get(file_path, [])
        unique_imports = _deduplicate_imports(imports)

        import_tree.append(
            {
                "path": file_path,
                "imports": unique_imports,
                "imported_by": file_imported_by.get(file_path, []),
            }
        )

    # Sort by connectivity (most connected files first)
    import_tree.sort(key=lambda x: len(x["imports"]) + len(x["imported_by"]), reverse=True)
    return import_tree


def _build_summary(import_tree: List[Dict]) -> Dict:
    """Build summary statistics for import tree (Issue #315)."""
    return {
        "total_files": len(import_tree),
        "total_import_relationships": sum(len(f["imports"]) for f in import_tree),
        "most_imported_files": [
            {"file": f["path"], "count": len(f["imported_by"])}
            for f in sorted(import_tree, key=lambda x: len(x["imported_by"]), reverse=True)[:10]
        ],
        "most_importing_files": [
            {"file": f["path"], "count": len(f["imports"])}
            for f in sorted(import_tree, key=lambda x: len(x["imports"]), reverse=True)[:10]
        ],
    }


# ------------------------------------------------------------------
# Background task endpoints — Celery (GH#6505)
# ------------------------------------------------------------------


@router.get("/analytics/import-tree/cached")
@bounded(60.0)
async def get_cached_import_tree_result(source_id: SourceIdQuery):
    """Return the latest completed import tree analysis result (#1540)."""
    return await cached_task_result(_REDIS_PREFIX, source_id, AnalysisSection.IMPORT_TREE)


@router.post("/analytics/import-tree/analyze")
@bounded(60.0)
async def start_import_tree_analysis_endpoint(source_id: SourceIdQuery):
    """Enqueue import tree analysis as a Celery task (GH#6505)."""
    result = run_import_tree_analysis.delay(source_id)
    await store_latest_task_id(source_scoped_prefix(_REDIS_PREFIX, source_id), result.id)
    return {"task_id": result.id, "status": "pending"}


@router.get("/analytics/import-tree/status/{task_id}", dependencies=[Depends(get_current_user)])
@bounded(60.0)
async def get_import_tree_status(task_id: str):
    """Get import tree analysis task status."""
    return known_task_status_or_404(task_id)


add_clear_stuck_route(
    router, "/analytics/import-tree/tasks/clear-stuck", name="clear_stuck_import_tasks", bounded_s=60.0
)
