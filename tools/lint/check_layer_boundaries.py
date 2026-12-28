#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22290: backend layers import downwards only, and raw environment reads stay in the config SSOT.

THE MATRIX (:data:`LAYERS` and :data:`RULES` are the machine copy; paths are prefixes)

======================  ==================================================================
layer                   what is in it
======================  ==================================================================
foundation              ``autobot_shared/``, backend ``config/`` and ``constants/``
base                    chat, knowledge, ``code_sources/``, ``llm_shared/``, login (``user_management/``,
                        ``security/``, ``auth_*``), ``events/``, the agent registry (#23841)
services                ``services/``
api                     ``api/`` except what is in the module layer
module                  ``llc/`` (Company OS), ``api/codebase_analytics/``, and the services only a
                        module imports: ``ai_line_view``, ``ai_line_change_proposal``,
                        ``source_run_record_cleanup_proposals``
(no layer)              every other backend file: agents, utils, initialization, tasks, ...
======================  ==================================================================

===========================  ====================  =========================================
rule                         may not happen        why
===========================  ====================  =========================================
foundation-imports-backend   foundation -> any     ``autobot_shared`` is a package of its own,
                             other backend code    used where the backend is not installed
imports-module               anything outside the  #23839 rule 2: the base never imports a
                             module layer ->       module. A module behind a service, a route
                             module                or an unlayered file is still behind the
                                                   base (#23849; #23842 removes the base's)
imports-api                  base, services ->     #22290's own matrix, not #23839: ``api/``
                             api                   is the HTTP surface, and what is below it
                                                   must be callable without a request
env-read-outside-ssot        anything outside the  one home for settings (``ssot_config``)
                             SSOT reads the env
===========================  ====================  =========================================

THE CONFIG SSOT is the top-level ``autobot_shared/ssot_*.py`` modules (``ssot_config`` and the
settings groups split out of it), ``env_utils.py`` (the typed readers) and ``env_registry*.py``.
Backend ``config/`` is not: it is a consumer of those, and its reads are baselined.

A RAW ENVIRONMENT READ is any use of ``os.environ``/``os.environb``/``os.getenv``/``os.getenvb``,
under any import alias, that is not purely a write (``environ[k] = v``, ``del environ[k]``,
``.update``, ``.clear``). ``environ[k] += v`` reads. Handing a copy of the environment to a
subprocess counts.

NOT SEEN, stated so a clean result is not read as more:

- calls to the typed readers in ``autobot_shared/env_utils.py``, ALLOWED on purpose because that
  module is part of the settings home; and pydantic ``BaseSettings`` classes, which read the
  environment without naming it;
- ``import_module(".kb", "llc")``, ``from os import *``, ``__import__("os")``,
  ``getattr(os, "getenv")``, and any module name built or looked up at run time (the router
  registry's ``"llc.api"`` strings, the celery task list);
- scope, except for parameters: an alias (``from os import getenv as read``) counts wherever its name
  is used in the file, unless the name is a required parameter there. A local variable that reuses
  the name of a reader or an importer is a finding: rename it. An alias of ``TYPE_CHECKING`` that is
  assigned anywhere in the file is not followed;
- transitive imports, ``TYPE_CHECKING``-only imports (they never execute), and code outside
  ``autobot-backend/`` and ``autobot_shared/``. Tests (and ``tests/``, ``testkit/``) are excluded.

BASELINE: ``repo_tests/layer_boundaries_baseline.txt``, ``path<TAB>rule<TAB>count``. It ONLY
SHRINKS. Counts are exact: more findings than recorded fails, and so do fewer, so a fixed
violation cannot stay listed. ``repo_tests/layer_boundaries_ratchet_22290_test.py`` fails a raised
count or a new row against the base commit; a moved or split file is a new row, so it is fixed
rather than re-listed. A rule added later is frozen once, by naming it in that test. There is no inline waiver.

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
from _comment_syntax import strip_trailing_comment  # noqa: E402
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
    "module": (
        f"{BACKEND}/llc/",
        f"{BACKEND}/api/codebase_analytics/",
        # Every production importer of these is in a module (#22290 review).
        f"{BACKEND}/services/ai_line_view.py",
        f"{BACKEND}/services/ai_line_change_proposal.py",
        f"{BACKEND}/services/source_run_record_cleanup_proposals.py",
    ),
    "foundation": (f"{SHARED}/", f"{BACKEND}/config/", f"{BACKEND}/constants/"),
    "base": tuple(
        f"{BACKEND}/{name}"
        for name in (
            "chat_workflow/",
            "chat_history/",
            "code_sources/",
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

#: Import rule -> (source layers, forbidden target kind). ``None`` is a backend file in no layer.
RULES: dict[str, tuple[tuple[str | None, ...], str]] = {
    "foundation-imports-backend": (("foundation",), "backend"),
    "imports-module": (("foundation", "base", "services", "api", None), "module"),
    "imports-api": (("base", "services"), "api"),
}

ALL_RULES = frozenset((*RULES, ENV_RULE))

_DOWNWARDS = (
    "import downwards, or have the layer above pass in what is needed here; "
    "what only a module can give needs a connection point (#23844), never an import"
)
_SSOT_ADVICE = "read the value through autobot_shared.ssot_config"

#: Backend packages that are themselves foundation, so foundation may import them.
_FOUNDATION_PACKAGES = frozenset({"config", "constants"})
_ENV_NAMES = frozenset({"environ", "environb", "getenv", "getenvb"})
_ENV_WRITERS = frozenset({"update", "clear"})
_IMPORTERS = ("import_module", "__import__")

#: Module -> member -> kind: the imports whose local name this guard follows.
_TRACKED_MEMBERS: dict[str, dict[str, str]] = {
    "os": dict.fromkeys(_ENV_NAMES, "env"),
    "importlib": {"import_module": "importer"},
    "typing": {"TYPE_CHECKING": "type-checking"},
}
#: Names followed without an import in sight.
_ALWAYS_TRACKED = {"os": "os", "TYPE_CHECKING": "type-checking", **dict.fromkeys(_IMPORTERS, "importer")}


def _layer_dotted_package(prefix: str) -> str:
    return prefix.removeprefix(f"{BACKEND}/").rstrip("/").removesuffix(".py").replace("/", ".")


_MODULE_PACKAGES = tuple(_layer_dotted_package(prefix) for prefix in LAYERS["module"])
#: A file outside the three lower layers can only break a rule by naming one of these.
_MODULE_WORDS = tuple(package.rpartition(".")[2] for package in _MODULE_PACKAGES)


def layer_of(rel: str) -> str | None:
    """The layer *rel* belongs to, or None."""
    return next((layer for layer, prefixes in LAYERS.items() if rel.startswith(prefixes)), None)


def is_ssot(rel: str) -> bool:
    """Whether *rel* is a config SSOT module, where environment reads belong."""
    head, _, name = rel.rpartition("/")
    return head == SHARED and (name.startswith(("ssot_", "env_registry")) or name == "env_utils.py")


def layer_in_scope(rel: str) -> bool:
    """A non-test ``.py`` file under the backend or the shared package."""
    parts = rel.split("/")
    if parts[0] not in (BACKEND, SHARED) or not rel.endswith(".py"):
        return False
    if {"tests", "testkit"} & set(parts[1:-1]):
        return False
    return not is_test_filename(parts[-1], include_js=False)


def backend_namespace(root: Path) -> frozenset[str]:
    """Top-level import names of the tracked backend files; untracked directories do not count."""
    parts = (rel.split("/")[1] for rel in tracked_paths(root, f"{BACKEND}/*.py"))
    return frozenset(part.removesuffix(".py") for part in parts)


def _tracked_aliases(node: ast.AST) -> dict[str, str]:
    """Name -> kind, for an import that binds a name this guard follows."""
    if isinstance(node, ast.Import):
        return {a.asname or "os": "os" for a in node.names if a.name == "os"}
    if not isinstance(node, ast.ImportFrom) or node.level:
        return {}
    members = _TRACKED_MEMBERS.get(node.module or "", {})
    return {a.asname or a.name: members[a.name] for a in node.names if a.name in members}


def _names_bound_to_something_else(node: ast.AST) -> set[str]:
    """Names *node* binds, whatever the syntax, unless it is the import of ``typing.TYPE_CHECKING`` itself."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        tracked = _tracked_aliases(node)
        bound = {alias.asname or alias.name.split(".")[0] for alias in node.names}
        return {name for name in bound if tracked.get(name) != "type-checking"}
    if isinstance(node, ast.Name):
        return set() if isinstance(node.ctx, ast.Load) else {node.id}
    if isinstance(node, (ast.alias, ast.keyword)):
        return set()  # an alias belongs to its import, above; a call's keyword binds nothing
    # def, class, except-as and match captures; a parameter; a match mapping's rest
    spelled = (getattr(node, field, None) for field in ("name", "arg", "rest"))
    return {name for name in spelled if isinstance(name, str)}


def _required_parameters(args: ast.arguments) -> set[str]:
    """Parameters without a default: ``def f(read=getenv)`` may well be the alias itself."""
    positional = [*args.posonlyargs, *args.args]
    required = positional[: len(positional) - len(args.defaults)]
    required += [arg for arg, default in zip(args.kwonlyargs, args.kw_defaults) if default is None]
    return {arg.arg for arg in (*required, args.vararg, args.kwarg) if arg is not None}


def _hidden_by_parameters(tree: ast.AST, followed: dict[str, set[str]]) -> set[int]:
    """``id()`` of every name that is a function's own parameter, closures over it included."""
    hidden: set[int] = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        names = _required_parameters(function.args) & followed.keys()
        if not names:
            continue
        body = [function.body] if isinstance(function, ast.Lambda) else function.body
        inside = [node for statement in body for node in ast.walk(statement)]
        for node in inside:  # imported again or declared global in here: count it
            names -= _tracked_aliases(node).keys()
            names -= set(node.names) if isinstance(node, (ast.Global, ast.Nonlocal)) else set()
        hidden.update(id(node) for node in inside if isinstance(node, ast.Name) and node.id in names)
    return hidden


def followed_references(tree: ast.AST) -> dict[int, set[str]]:
    """``id(name node)`` -> what it may refer to: ``os``, ``env``, ``importer``, ``type-checking``.

    An alias counts in the whole file, so a doubt is a finding. Only a required parameter of the
    same name hides it. A ``TYPE_CHECKING`` alias excuses imports, so there a doubt withdraws it.
    *tree* must outlive the result.
    """
    followed = {name: {kind} for name, kind in _ALWAYS_TRACKED.items()}
    names = [node for node in ast.walk(tree) if isinstance(node, ast.Name)]
    for node in ast.walk(tree):
        for name, kind in _tracked_aliases(node).items():
            followed.setdefault(name, set()).add(kind)
    rebound = {name for node in ast.walk(tree) for name in _names_bound_to_something_else(node)}
    for name in rebound - {"TYPE_CHECKING"}:
        followed.get(name, set()).discard("type-checking")
    hidden = _hidden_by_parameters(tree, followed)
    return {id(node): followed[node.id] for node in names if node.id in followed and id(node) not in hidden}


def _is_type_checking_guard(test: ast.expr, refs: dict[int, set[str]]) -> bool:
    return "type-checking" in refs.get(id(test), ()) or getattr(test, "attr", None) == "TYPE_CHECKING"


def _runtime_nodes(tree: ast.AST, refs: dict[int, set[str]]) -> Iterator[ast.AST]:
    """Every node, lazy imports included, except the body of an ``if TYPE_CHECKING:``."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, ast.If) and _is_type_checking_guard(node.test, refs):
            stack.extend(node.orelse)
        else:
            stack.extend(ast.iter_child_nodes(node))


def _string_import(node: ast.Call, refs: dict[int, set[str]]) -> list[str]:
    """The literal module name a ``import_module("x")`` or ``import_module(name="x")`` call loads."""
    if "importer" not in refs.get(id(node.func), ()) and getattr(node.func, "attr", None) not in _IMPORTERS:
        return []
    values = [*node.args[:1], *(kw.value for kw in node.keywords if kw.arg == "name")]
    return [v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str)]


def _imported_dotted_names(node: ast.AST, rel: str, refs: dict[int, set[str]]) -> list[str]:
    """Dotted names one node of *rel* imports; ``from a import b`` yields ``a.b``."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = node.module
        if node.level:
            package = rel.removeprefix(f"{BACKEND}/").split("/")[:-1]
            if node.level > len(package) + 1:
                return []  # climbs above autobot-backend/: there is nothing there to name
            anchor = package[: len(package) - node.level + 1]
            base = ".".join([*anchor, *([node.module] if node.module else [])])
        return [f"{base}.{alias.name}" for alias in node.names]
    return _string_import(node, refs) if isinstance(node, ast.Call) else []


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
    refs = followed_references(tree)
    for node in _runtime_nodes(tree, refs):
        names = _imported_dotted_names(node, rel, refs)
        for rule, kind in rules:
            hit = next((name for name in names if kind in _target_kinds(name, namespace)), None)
            if hit:
                yield rule, node.lineno, hit


def _is_env_ref(node: ast.AST, refs: dict[int, set[str]]) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _ENV_NAMES and "os" in refs.get(id(node.value), ())
    return isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and "env" in refs.get(id(node), ())


def _is_write(parent: ast.AST) -> bool:
    if isinstance(parent, ast.Subscript):
        return not isinstance(parent.ctx, ast.Load)
    return isinstance(parent, ast.Attribute) and parent.attr in _ENV_WRITERS


def env_read_lines(tree: ast.AST) -> list[int]:
    """Line of every raw environment read."""
    refs = followed_references(tree)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    augmented = {node.target for node in ast.walk(tree) if isinstance(node, ast.AugAssign)}
    return sorted(
        node.lineno
        for node in parents
        if _is_env_ref(node, refs) and (parents[node] in augmented or not _is_write(parents[node]))
    )


def file_findings(rel: str, source: str, namespace: frozenset[str]) -> list[tuple[str, int, str]]:
    """Every ``(rule, line, detail)`` in one in-scope file."""
    reads_env = not is_ssot(rel) and ("environ" in source or "getenv" in source)
    layer = layer_of(rel)
    lower = layer in ("foundation", "base", "services")
    # A string import may spell the module in pieces or escapes, so the call itself is reason enough to parse.
    names_module = layer != "module" and any(word in source for word in (*_MODULE_WORDS, *_IMPORTERS))
    if not (reads_env or lower or names_module):
        return []  # no rule can apply, so the parse (most of the sweep's time) is skipped
    tree = parse(source, filename=rel)
    found = list(import_findings(rel, tree, namespace))
    if reads_env:
        found.extend((ENV_RULE, line, "raw environment read") for line in env_read_lines(tree))
    return found


def scan_layers(root: Path, files: list[str]) -> dict[tuple[str, str], list[tuple[int, str]]]:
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


def parse_layer_baseline(text: str, known_rules: frozenset[str] | None = ALL_RULES) -> dict[tuple[str, str], int]:
    """``(path, rule) -> count``; a malformed, unknown or repeated row is refused.

    ``known_rules=None`` takes any rule name: the base branch may hold a rule since renamed or retired.
    """
    allowed: dict[tuple[str, str], int] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        row = strip_trailing_comment(line, ("#",))
        if not row.strip():
            continue
        parts = row.split("\t")
        valid = (
            len(parts) == 3
            and (known_rules is None or parts[1] in known_rules)
            and parts[2].rstrip(" ").isdigit()  # the space before a trailing comment
            and int(parts[2]) > 0
        )
        if not valid or (parts[0], parts[1]) in allowed:
            raise VacuousScan(f"{BASELINE_REL}:{number}: malformed or repeated row")
        allowed[(parts[0], parts[1])] = int(parts[2])
    return allowed


def load_layer_baseline(path: Path) -> dict[tuple[str, str], int]:
    if not path.is_file():
        raise VacuousScan(f"{BASELINE_REL} is missing")
    return parse_layer_baseline(path.read_text(encoding="utf-8"))


def _stale_row(rel: str, rule: str, limit: int, found: int) -> str:
    """The message for a row above what the file holds, naming the edit that fixes it."""
    fix = f"write this row instead: {rel}\t{rule}\t{found}" if found else "delete it"
    return f"{BASELINE_REL}: stale row {rel} [{rule}] records {limit}, found {found}: {fix}"


def compare_layer_counts(found: dict, allowed: dict[tuple[str, str], int], checked: set[str] | None) -> list[str]:
    """Finding lines for every count that differs. *checked* limits a changed-files run; None is all."""
    findings = []
    for key in sorted(set(found) | set(allowed)):
        rel, rule = key
        if checked is not None and rel not in checked:
            continue
        hits, limit = sorted(found.get(key, [])), allowed.get(key, 0)
        advice = _SSOT_ADVICE if rule == ENV_RULE else _DOWNWARDS
        if len(hits) > limit:
            findings.extend(
                format_finding(rel, line, f"[{rule}] {detail} (baseline allows {limit}, found {len(hits)}): {advice}")
                for line, detail in hits
            )
        elif len(hits) < limit:
            findings.append(_stale_row(rel, rule, limit, len(hits)))
    return findings


def _full_sweep_files(root: Path) -> list[str]:
    """Every tracked in-scope file, after proving each layer prefix still matches one."""
    files = [rel for rel in tracked_paths(root, f"{BACKEND}/*.py", f"{SHARED}/*.py") if layer_in_scope(rel)]
    empty = [p for prefixes in LAYERS.values() for p in prefixes if not any(f.startswith(p) for f in files)]
    if empty:
        raise VacuousScan(f"layer prefix(es) match no file: {', '.join(empty)}")
    return files


def is_full_run(argv: list[str]) -> bool:
    """No files given, or the baseline itself changed."""
    return not argv or any(arg.endswith(BASELINE_REL.rpartition("/")[2]) for arg in argv)


def collect_layer_findings(argv: list[str], root: Path) -> tuple[int, list[str]]:
    """``(files examined, finding lines)``."""
    allowed = load_layer_baseline(root / BASELINE_REL)
    if is_full_run(argv):
        files, checked = _full_sweep_files(root), None
    else:
        files = [rel for rel in argv if layer_in_scope(rel) and (root / rel).is_file()]
        checked = set(files)
    return len(files), compare_layer_counts(scan_layers(root, files), allowed, checked)


def _layer_summary(count: int) -> str:
    return f"[{HOOK_ID}] {count} finding(s). The matrix is in tools/lint/check_layer_boundaries.py (#22290)."


def main(argv: list[str] | None = None) -> int:
    return run_anchored(
        HOOK_ID,
        collect_layer_findings,
        sys.argv[1:] if argv is None else argv,
        anchor=Path(__file__),
        floor=SCAN_FLOOR,
        summary=_layer_summary,
        full_repo_of=is_full_run,
    )


if __name__ == "__main__":
    sys.exit(main())
