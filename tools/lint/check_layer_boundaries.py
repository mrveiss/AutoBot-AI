#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22290: backend layers import downwards only, and only the config SSOT reads the environment.

THE MATRIX (:data:`LAYERS` and :data:`RULES` are the machine copy; paths are prefixes)

======================  ==================================================================
layer                   what is in it
======================  ==================================================================
foundation              ``autobot_shared/``, backend ``config/`` and ``constants/``
base                    chat, knowledge, ``llm_shared/``, login (``user_management/``,
                        ``security/``, ``auth_*``), ``events/``, the agent registry (#23841)
services                ``services/``
api                     ``api/`` except the module below
module                  ``llc/`` (Company OS) and ``api/codebase_analytics/``
======================  ==================================================================

A backend file in none of these is in no layer: the import rules do not apply to it.

===========================  ====================  =========================================
rule                         may not happen        why
===========================  ====================  =========================================
foundation-imports-backend   foundation -> any     ``autobot_shared`` is a package of its own,
                             other backend code    used where the backend is not installed
base-imports-module          base -> module        #23839 rule 2: the base never imports a
                                                   module (#23842 removes the ``llc`` sites)
services-imports-module      services -> module    the base imports services, so a module
                                                   behind a service is one behind the base
imports-api                  base, services ->     ``api/`` is the HTTP surface; what is below
                             api                   it must be callable without a request
env-read-outside-ssot        anything outside the  one home for settings (``ssot_config``)
                             SSOT reads the env
===========================  ====================  =========================================

THE CONFIG SSOT is the top-level ``autobot_shared/ssot_*.py`` modules (``ssot_config`` and the
settings groups split out of it), ``env_utils.py`` (the typed readers) and ``env_registry*.py``.
Backend ``config/`` is not: it is a consumer of those, and its reads are baselined.

AN ENVIRONMENT READ is any use of ``os.environ``/``os.environb``/``os.getenv``/``os.getenvb``,
under any import alias, that is not purely a write (``environ[k] = v``, ``del environ[k]``,
``.update``, ``.clear``). Handing a copy of the environment to a subprocess counts.

NOT SEEN, stated so a clean result is not read as more: transitive imports, relative imports,
a module name built at run time, ``TYPE_CHECKING``-only imports (they never execute), and code
outside ``autobot-backend/`` and ``autobot_shared/``. Tests (and ``tests/``, ``testkit/``) are
excluded.

BASELINE: ``repo_tests/layer_boundaries_baseline.txt``, ``path<TAB>rule<TAB>count``. It ONLY
SHRINKS. Counts are exact: more findings than recorded fails, and so do fewer, so a fixed
violation cannot stay listed. There is no inline waiver.

Usage: ``python3 tools/lint/check_layer_boundaries.py [files...]``; no files sweeps the tree.
Exit ``0`` clean, ``1`` findings, ``2`` the sweep proved nothing.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Iterator

# Sibling-directory insert (#13842): resolves as a script and as an imported module alike.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _check_harness import VacuousScan, format_finding, run_anchored  # noqa: E402
from _parse_cache import parse  # noqa: E402
from _scan_helpers import tracked_paths  # noqa: E402

from autobot_shared.testfile_names import is_test_filename  # noqa: E402

HOOK_ID = "layer-boundaries"
BACKEND = "autobot-backend"
SHARED = "autobot_shared"
BASELINE_REL = "repo_tests/layer_boundaries_baseline.txt"

#: Floor for the full sweep's non-test files (3,830 when frozen).
SCAN_FLOOR = 3200

#: Layer -> repo-relative path prefixes. ``module`` is listed first so it wins over ``api``.
#: Every prefix must match a file in a full sweep, so a renamed package cannot leave its layer unseen.
LAYERS: dict[str, tuple[str, ...]] = {
    "module": (f"{BACKEND}/llc/", f"{BACKEND}/api/codebase_analytics/"),
    "foundation": (f"{SHARED}/", f"{BACKEND}/config/", f"{BACKEND}/constants/"),
    "base": tuple(
        f"{BACKEND}/{name}"
        for name in (
            "chat_workflow/",
            "chat_history/",
            "async_chat_workflow.py",
            "knowledge/",
            "knowledge_",
            "llm_shared/",
            "user_management/",
            "security/",
            "auth_",
            "events/",
            "orchestration/agent_registry.py",
        )
    ),
    "services": (f"{BACKEND}/services/",),
    "api": (f"{BACKEND}/api/",),
}

ENV_RULE = "env-read-outside-ssot"

#: Import rule -> (source layers, forbidden target kind).
RULES: dict[str, tuple[tuple[str, ...], str]] = {
    "foundation-imports-backend": (("foundation",), "backend"),
    "base-imports-module": (("base",), "module"),
    "services-imports-module": (("services",), "module"),
    "imports-api": (("base", "services"), "api"),
}

#: Backend packages that are themselves foundation, so foundation may import them.
_FOUNDATION_PACKAGES = frozenset({"config", "constants"})
_ENV_NAMES = frozenset({"environ", "environb", "getenv", "getenvb"})
_ENV_WRITERS = frozenset({"update", "clear"})


def _dotted(prefix: str) -> str:
    return prefix.removeprefix(f"{BACKEND}/").rstrip("/").replace("/", ".")


_MODULE_PACKAGES = tuple(_dotted(prefix) for prefix in LAYERS["module"])


def layer_of(rel: str) -> str | None:
    """The layer *rel* belongs to, or None."""
    return next((layer for layer, prefixes in LAYERS.items() if rel.startswith(prefixes)), None)


def is_ssot(rel: str) -> bool:
    """Whether *rel* is a config SSOT module, where environment reads belong."""
    head, _, name = rel.rpartition("/")
    return head == SHARED and (name.startswith(("ssot_", "env_registry")) or name == "env_utils.py")


def in_scope(rel: str) -> bool:
    """A non-test ``.py`` file under the backend or the shared package."""
    parts = rel.split("/")
    if parts[0] not in (BACKEND, SHARED) or not rel.endswith(".py"):
        return False
    if {"tests", "testkit"} & set(parts[1:-1]):
        return False
    return not is_test_filename(parts[-1], include_js=False)


def backend_namespace(root: Path) -> frozenset[str]:
    """Top-level import names under the backend, derived so a new package is covered the day it lands."""
    entries = (root / BACKEND).iterdir() if (root / BACKEND).is_dir() else ()
    return frozenset(
        entry.stem if entry.suffix == ".py" else entry.name
        for entry in entries
        if (entry.is_dir() or entry.suffix == ".py") and not entry.name.startswith((".", "__"))
    )


def _is_type_checking(test: ast.expr) -> bool:
    return getattr(test, "id", getattr(test, "attr", None)) == "TYPE_CHECKING"


def _runtime_nodes(tree: ast.AST) -> Iterator[ast.AST]:
    """Every node, lazy imports included, except the body of an ``if TYPE_CHECKING:``."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            stack.extend(node.orelse)
        else:
            stack.extend(ast.iter_child_nodes(node))


def _imported_names(node: ast.AST) -> list[str]:
    """Absolute dotted names one node imports; ``from a import b`` yields ``a.b``."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [f"{node.module}.{alias.name}" for alias in node.names] if node.level == 0 else []
    if isinstance(node, ast.Call) and node.args:
        func = getattr(node.func, "id", getattr(node.func, "attr", None))
        arg = node.args[0]
        if func in ("import_module", "__import__") and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return [arg.value]
    return []


def _target_kinds(dotted: str, namespace: frozenset[str]) -> set[str]:
    """Which forbidden-target kinds one dotted name falls in."""
    top = dotted.split(".")[0]
    kinds = set()
    if top in namespace and top not in _FOUNDATION_PACKAGES:
        kinds.add("backend")
    if any(dotted == pkg or dotted.startswith(f"{pkg}.") for pkg in _MODULE_PACKAGES):
        kinds.add("module")
    elif top == "api":
        kinds.add("api")
    return kinds


def import_findings(rel: str, tree: ast.AST, namespace: frozenset[str]) -> Iterator[tuple[str, int, str]]:
    """``(rule, line, imported name)``, once per rule per import statement."""
    layer = layer_of(rel)
    rules = [(rule, kind) for rule, (sources, kind) in RULES.items() if layer in sources]
    if not rules:
        return
    for node in _runtime_nodes(tree):
        names = _imported_names(node)
        for rule, kind in rules:
            hit = next((name for name in names if kind in _target_kinds(name, namespace)), None)
            if hit:
                yield rule, node.lineno, hit


def _os_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Local names bound to the ``os`` module, and to its environment members."""
    modules, members = {"os"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name == "os" and a.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and node.level == 0:
            members.update(a.asname or a.name for a in node.names if a.name in _ENV_NAMES)
    return modules, members


def _is_env_ref(node: ast.AST, modules: set[str], members: set[str]) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _ENV_NAMES and isinstance(node.value, ast.Name) and node.value.id in modules
    return isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in members


def _is_write(parent: ast.AST) -> bool:
    if isinstance(parent, ast.Subscript):
        return not isinstance(parent.ctx, ast.Load)
    return isinstance(parent, ast.Attribute) and parent.attr in _ENV_WRITERS


def env_read_lines(tree: ast.AST) -> list[int]:
    """Line of every environment read."""
    modules, members = _os_bindings(tree)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    return sorted(
        node.lineno for node in parents if _is_env_ref(node, modules, members) and not _is_write(parents[node])
    )


def file_findings(rel: str, source: str, namespace: frozenset[str]) -> list[tuple[str, int, str]]:
    """Every ``(rule, line, detail)`` in one in-scope file."""
    reads_env = not is_ssot(rel) and ("environ" in source or "getenv" in source)
    if not reads_env and layer_of(rel) is None:
        return []  # neither rule can apply, so the parse (most of the sweep's time) is skipped
    tree = parse(source, filename=rel)
    found = list(import_findings(rel, tree, namespace))
    if reads_env:
        found.extend((ENV_RULE, line, "environment read") for line in env_read_lines(tree))
    return found


def scan(root: Path, files: list[str]) -> dict[tuple[str, str], list[tuple[int, str]]]:
    """``(path, rule) -> [(line, detail)]``. An unreadable file is refused, never skipped."""
    namespace = backend_namespace(root)
    found: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for rel in files:
        try:
            hits = file_findings(rel, (root / rel).read_text(encoding="utf-8"), namespace)
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            raise VacuousScan(f"{rel} could not be read and parsed: {exc}") from exc
        for rule, line, detail in hits:
            found.setdefault((rel, rule), []).append((line, detail))
    return found


def load_baseline(path: Path) -> dict[tuple[str, str], int]:
    """``(path, rule) -> count``; a malformed, unknown or repeated row is refused."""
    if not path.is_file():
        raise VacuousScan(f"{BASELINE_REL} is missing")
    allowed: dict[tuple[str, str], int] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        valid = len(parts) == 3 and parts[1] in (*RULES, ENV_RULE) and parts[2].isdigit() and int(parts[2]) > 0
        if not valid or (parts[0], parts[1]) in allowed:
            raise VacuousScan(f"{BASELINE_REL}:{number}: malformed or repeated row")
        allowed[(parts[0], parts[1])] = int(parts[2])
    return allowed


def compare(found: dict, allowed: dict[tuple[str, str], int], checked: set[str] | None) -> list[str]:
    """Finding lines for every count that differs. *checked* limits a changed-files run; None is all."""
    findings = []
    for key in sorted(set(found) | set(allowed)):
        rel, rule = key
        if checked is not None and rel not in checked:
            continue
        hits, limit = sorted(found.get(key, [])), allowed.get(key, 0)
        if len(hits) > limit:
            findings.extend(
                format_finding(rel, line, f"[{rule}] {detail} (baseline allows {limit}, found {len(hits)})")
                for line, detail in hits
            )
        elif len(hits) < limit:
            findings.append(
                f"{BASELINE_REL}: stale: {rel} [{rule}] records {limit}, found {len(hits)} -- "
                "lower the count, or delete the row at 0"
            )
    return findings


def _full_sweep_files(root: Path) -> list[str]:
    """Every tracked in-scope file, after proving each layer prefix still matches one."""
    files = [rel for rel in tracked_paths(root, f"{BACKEND}/*.py", f"{SHARED}/*.py") if in_scope(rel)]
    empty = [p for prefixes in LAYERS.values() for p in prefixes if not any(f.startswith(p) for f in files)]
    if empty:
        raise VacuousScan(f"layer prefix(es) match no file: {', '.join(empty)}")
    return files


def is_full_run(argv: list[str]) -> bool:
    """No files given, or the baseline itself changed."""
    return not argv or any(arg.endswith(BASELINE_REL.rpartition("/")[2]) for arg in argv)


def collect(argv: list[str], root: Path) -> tuple[int, list[str]]:
    """``(files examined, finding lines)``."""
    allowed = load_baseline(root / BASELINE_REL)
    if is_full_run(argv):
        files, checked = _full_sweep_files(root), None
    else:
        files = [rel for rel in argv if in_scope(rel) and (root / rel).is_file()]
        checked = set(files)
    return len(files), compare(scan(root, files), allowed, checked)


def _summary(count: int) -> str:
    return f"[{HOOK_ID}] {count} finding(s). The matrix is in tools/lint/check_layer_boundaries.py (#22290)."


def main(argv: list[str] | None = None) -> int:
    return run_anchored(
        HOOK_ID,
        collect,
        sys.argv[1:] if argv is None else argv,
        anchor=Path(__file__),
        floor=SCAN_FLOOR,
        summary=_summary,
        full_repo_of=is_full_run,
    )


if __name__ == "__main__":
    sys.exit(main())
