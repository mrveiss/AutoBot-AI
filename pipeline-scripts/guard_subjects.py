# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guard subjects: which component a ``repo_tests`` module reads, declared by the module (#22586, #22584).

A ``repo_tests`` module may declare ``SUBJECTS = ("frontend",)`` at module level. The declaration is read
statically (AST), never imported. No declaration means *global*: the module is selected by every plan.

A declaration is only as good as the module's own words, so it is accepted only when:

* the module's string literals, and those of every ``repo_tests`` helper it imports (transitively), name
  no subject tree other than the declared ones, and name every declared one (an unambiguous read);
* neither the module nor those helpers walk the repository from its root (``rglob``, ``os.walk``,
  ``os.scandir``, ``os.listdir``, a non-literal ``glob``, ``git ls-files``, ``git grep``, a root-level
  ``iterdir``): a walker reads every component by construction.

A test also reaches paths through repo-local code that is not a ``repo_tests`` helper (#22805): a generator it
loads by path (``spec_from_file_location(... / "gen.py")``), a script it imports bare, a ``tools`` module, a
backend module it imports. Those files are followed (``script_closure``): a file under a subject tree names that
subject by where it lives, and any file names the subjects its module-level constants (``NAME = "path"``) hold.
Only constants count, not every literal: they are what an importer can reach by name, where an emitter's
templates and error messages describe output, not a read.

``autobot_shared`` and ``tools`` modules are followed the same way. ``autobot_shared`` is a leaf, like a backend
module: a test reads the module it imports, not the modules that one imports in turn.

A dotted import resolves to ``x.py`` or to ``x/__init__.py`` (a package). Every followed path is confined to the
repository (``validate_path``): an absolute or ``..`` literal, or a symlink out of the tree, is dropped.

KNOWN LIMIT: third-party packages, and repo code reached only through a name this module cannot resolve (a path
built at runtime), are not followed.

The resolver maps changed paths to selected subjects. A path no subject root claims selects every
subject (fail closed), as does an empty change list. This phase only REPORTS what a scoped run would skip.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import sys
from pathlib import Path, PurePosixPath

for _entry in (str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from repo_tests._docstring_restatement import docstring_node_ids  # noqa: E402

from autobot_shared.security.path_validator import validate_path  # noqa: E402
from tools.lint import _parse_cache as parse_cache  # noqa: E402

#: The product test roots that run in the backend interpreter, and the one that runs under the SLM interpreter
#: (the python-shard step of ci.yml runs the first set in one session and the second in another).
OWN_TEST_ROOTS = ("autobot-backend", "autobot-tts-worker", "libs", "plugins/core-plugins")
SLM_ROOT = "autobot-slm-backend"

#: The subjects a module may declare. Each maps to the roots whose change selects it.
SUBJECT_ROOTS: dict[str, tuple[str, ...]] = {
    "backend": tuple(OWN_TEST_ROOTS),
    "slm": (SLM_ROOT,),
    "frontend": ("autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui"),
}

#: A literal naming one of these trees is a read of that subject.
SUBJECT_NAMES: dict[str, re.Pattern[str]] = {
    "backend": re.compile(r"autobot-backend|autobot-tts-worker|plugins/core-plugins"),
    "slm": re.compile(r"autobot-slm-backend"),
    "frontend": re.compile(r"autobot-frontend|autobot-slm-frontend|autobot-ui"),
}

#: Inside a subject root, a file of this name configures the build or the deployment rather than the
#: component's code, so it is not claimed: its change selects everything.
EVERYTHING_NAMES = ("requirements*.txt", "pyproject.toml", "Dockerfile*", "package.json", "package-lock.json")
EVERYTHING_SEGMENTS = ("ansible",)

#: A call of one of these attribute names walks a tree, whatever its root.
_WALK_ATTRS = frozenset({"rglob", "walk", "scandir", "listdir"})
_WALK_LITERALS = ("ls-files", "ls-tree")
_GUARD_DIR = "repo_tests"
_TEST_GLOBS = ("test_*.py", "*_test.py")
_ROOT_NAME = re.compile(r"root", re.IGNORECASE)
_HELPER_PREFIX = "repo_tests"


class SubjectError(ValueError):
    """A ``SUBJECTS`` declaration that is malformed."""


def _declared_nodes(tree: ast.Module) -> list[ast.expr]:
    found: list[ast.expr] = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SUBJECTS" for t in node.targets):
            found.append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "SUBJECTS":
            if node.value is not None:
                found.append(node.value)
    return found


def parse_subjects(source: str) -> tuple[str, ...] | None:
    """The module's declared subjects, or None when it declares none (global). Raises ``SubjectError``."""
    found = _declared_nodes(ast.parse(source))
    if not found:
        return None
    if len(found) > 1:
        raise SubjectError("SUBJECTS is declared more than once")
    node = found[0]
    if not isinstance(node, (ast.Tuple, ast.List)) or not node.elts:
        raise SubjectError("SUBJECTS must be a non-empty tuple or list literal")
    names = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    if len(names) != len(node.elts) or len(set(names)) != len(names):
        raise SubjectError("SUBJECTS must hold distinct string literals")
    unknown = sorted(set(names) - set(SUBJECT_ROOTS))
    if unknown:
        raise SubjectError(f"unknown subject(s) {unknown}; known: {sorted(SUBJECT_ROOTS)}")
    return tuple(names)


def string_literals(tree: ast.AST) -> list[str]:
    """Every string constant that is not a docstring (f-string text parts included)."""
    skip = docstring_node_ids(tree)
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip
    ]


def _subjects_named_by(literals: list[str]) -> frozenset[str]:
    return frozenset(s for s, pat in SUBJECT_NAMES.items() if any(pat.search(t) for t in literals))


def named_subjects(source: str) -> frozenset[str]:
    """The subjects whose trees the module's literals name."""
    return _subjects_named_by(string_literals(ast.parse(source)))


def _is_root_receiver(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return bool(_ROOT_NAME.search(node.id))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return bool(_ROOT_NAME.search(node.func.id))
    return False


def _glob_walks(call: ast.Call) -> bool:
    """A ``.glob()`` walks unless its pattern is a literal with no ``**`` (a non-literal one is unknowable)."""
    if not call.args:
        return False
    first = call.args[0]
    if isinstance(first, ast.Constant):
        return "**" in str(first.value)
    return True


def _is_git_grep(node: ast.AST) -> bool:
    """``git grep`` as one string, or as ``"git"`` ... ``"grep"`` in an argv list."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "git grep" in node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        words = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return "git" in words and "grep" in words[words.index("git") :]
    return False


_AstNames = tuple[frozenset[str], frozenset[str]]
_NO_AST_NAMES: _AstNames = (frozenset(), frozenset())


def _import_bindings(n: ast.AST) -> tuple[set[str], set[str], set[str]]:
    """``(ast module names, ast.walk names, other names)`` an import statement binds."""
    modules: set[str] = set()
    walkers: set[str] = set()
    other: set[str] = set()
    for a in n.names:  # type: ignore[attr-defined]
        bound = a.asname or a.name.split(".")[0]
        if isinstance(n, ast.Import) and a.name == "ast":
            modules.add(bound)
        elif isinstance(n, ast.ImportFrom) and n.module == "ast" and not n.level and a.name == "walk":
            walkers.add(bound)
        else:
            other.add(bound)
    return modules, walkers, other


def _other_bindings(n: ast.AST) -> set[str]:
    """Names a non-import node binds: assignment/loop/with targets, def and class names, arguments, match captures."""
    if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
        return {n.id}
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {n.name}
    if isinstance(n, ast.arg):
        return {n.arg}
    if isinstance(n, ast.ExceptHandler) and n.name:
        return {n.name}
    if isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
        return {n.name}
    if isinstance(n, ast.MatchMapping) and n.rest:
        return {n.rest}
    return set()


def _ast_aliases(tree: ast.AST) -> _AstNames:
    """Names bound only to ``ast`` / ``ast.walk``; a name also bound any other way is not exempt (fails closed)."""
    modules: set[str] = set()
    walkers: set[str] = set()
    other: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            m, w, o = _import_bindings(n)
            modules |= m
            walkers |= w
            other |= o
        else:
            other |= _other_bindings(n)
    return frozenset(modules - other), frozenset(walkers - other)


def _walks(node: ast.AST, ast_names: _AstNames = _NO_AST_NAMES) -> bool:
    """``ast.walk`` (by any alias) walks syntax, not a filesystem; any other ``walk`` fails closed."""
    modules, walkers = ast_names
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id in _WALK_ATTRS and node.func.id not in walkers
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        attr = node.func.attr
        if attr == "walk" and isinstance(node.func.value, ast.Name) and node.func.value.id in modules:
            return False
        if attr in _WALK_ATTRS:
            return True
        if attr == "iterdir" and _is_root_receiver(node.func.value):
            return True
        if attr == "glob":
            return _glob_walks(node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in _WALK_LITERALS:
        return True
    return _is_git_grep(node)


def walks_repo(source: str) -> bool:
    """True when the module walks a tree from a root: it reads every component, so it cannot be scoped."""
    tree = ast.parse(source)
    skip = docstring_node_ids(tree)
    names = _ast_aliases(tree)
    return any(_walks(n, names) for n in ast.walk(tree) if id(n) not in skip)


def helper_modules(source: str) -> frozenset[str]:
    """Dotted ``repo_tests`` modules the source imports (``repo_tests.x`` and ``from repo_tests import x``)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == _HELPER_PREFIX:
                found.update(f"{_HELPER_PREFIX}.{a.name}" for a in node.names)
            elif node.module.startswith(_HELPER_PREFIX + "."):
                found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.startswith(_HELPER_PREFIX + "."))
    return frozenset(found)


def _helper_path(root: Path, dotted: str) -> Path | None:
    candidate = root.joinpath(*dotted.split(".")).with_suffix(".py")
    return candidate if candidate.is_file() else None


def helper_closure(root: Path, source: str) -> dict[str, str]:
    """``{dotted name: source}`` of every ``repo_tests`` helper the source reaches, transitively."""
    seen: dict[str, str] = {}
    queue = sorted(helper_modules(source))
    while queue:
        name = queue.pop()
        path = _helper_path(root, name)
        if name in seen or path is None:
            continue
        seen[name] = path.read_text(encoding="utf-8")
        queue.extend(sorted(helper_modules(seen[name])))
    return seen


#: Where a test's bare imports and path-loaded scripts are looked for (#22805), repo-relative.
SCRIPT_DIRS = (
    "scripts",
    "tools",
    "pipeline-scripts",
    "autobot-infrastructure/shared/scripts",
    "autobot-frontend/scripts",
)
_IMPORT_BASES = ("autobot-backend", *SCRIPT_DIRS)
_LOCAL_PACKAGES = ("tools", "autobot_shared")
#: A followed file under one of these trees is read by location and not expanded (its own imports are not a read).
_LEAF_TREES = ("autobot-backend/", "autobot_shared/")


def _import_names(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.append(node.module)
            names.extend(f"{node.module}.{a.name}" for a in node.names)
    return names


def _module_files(dotted: str) -> list[str]:
    """Candidate files of a dotted import: ``x.py``, and ``x/__init__.py`` for a package (#22805)."""
    stem = dotted.replace(".", "/")
    bases = [*_IMPORT_BASES, *([""] if dotted.split(".")[0] in _LOCAL_PACKAGES else [])]
    return [f"{b}/{f}" if b else f for b in bases for f in (f"{stem}.py", f"{stem}/__init__.py")]


#: A root that exists only as a name: ``validate_path`` decodes and normalises ``rel`` against it, never against
#: the real checkout, whose own ``%XX`` or confusable characters it would otherwise rewrite (#22805).
_NAME_ONLY_ROOT = "/guard-subjects-name-only-root"


def _confined(root: Path, rel: str) -> str | None:
    """The repo-relative path of ``rel`` when it is an existing file inside ``root``, else ``None`` (#22805).

    Only ``rel`` goes through ``validate_path`` (decoded, ``..`` and absolute literals dropped), against a
    name-only root, so the checkout root is never decoded. The validated part is then joined onto the real
    root and resolved again: a symlink out of the tree, or a missing file, is dropped there.
    """
    if rel.startswith("/"):
        return None
    try:
        inside = validate_path(f"{_NAME_ONLY_ROOT}/{rel}", [_NAME_ONLY_ROOT])
    except ValueError:
        return None
    clean = inside.relative_to(os.path.realpath(_NAME_ONLY_ROOT))
    real_root = Path(root).resolve()
    target = (real_root / clean).resolve()
    if not target.is_file() or not target.is_relative_to(real_root):
        return None
    return target.relative_to(real_root).as_posix()


def _literal_files(literal: str) -> list[str]:
    return [literal] if "/" in literal else [f"{d}/{literal}" for d in SCRIPT_DIRS]


def _reachable_files(root: Path, source: str) -> list[str]:
    """Repo-relative files the source imports or names as a ``*.py`` path, that exist (#22805)."""
    tree = parse_cache.parse(source)
    found = [f for n in _import_names(tree) if not n.startswith(_HELPER_PREFIX) for f in _module_files(n)]
    found += [f for t in string_literals(tree) if t.endswith(".py") and " " not in t for f in _literal_files(t)]
    return [c for c in dict.fromkeys(_confined(root, f) for f in dict.fromkeys(found)) if c]


def script_closure(root: Path, sources: list[str]) -> dict[str, str]:
    """``{repo-relative path: source}`` of the repo-local non-``repo_tests`` files the sources reach (#22805)."""
    seen: dict[str, str] = {}
    queue = [f for source in sources for f in _reachable_files(root, source)]
    while queue:
        rel = queue.pop()
        if rel in seen:
            continue
        seen[rel] = (root / rel).read_text(encoding="utf-8")
        if not rel.startswith(_LEAF_TREES):
            queue.extend(_reachable_files(root, seen[rel]))
    return seen


def constant_literals(tree: ast.Module) -> list[str]:
    """String literals held by module-level assignments: what an importer can reach by name (#22805)."""
    values = [n.value for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None]
    return [c.value for v in values for c in ast.walk(v) if isinstance(c, ast.Constant) and isinstance(c.value, str)]


def followed_subjects(rel: str, text: str) -> frozenset[str]:
    """The subjects a followed file names: by where it lives, and by the paths its constants hold (#22805)."""
    return _subjects_named_by([rel, *constant_literals(parse_cache.parse(text))])


def guard_modules(root: Path) -> list[Path]:
    """Every ``repo_tests`` test module, nested ones included: the one list the report and the sweep share."""
    found = {p for pattern in _TEST_GLOBS for p in (root / _GUARD_DIR).rglob(pattern)}
    return sorted(found)


def declaration_problems(root: Path, source: str) -> list[str]:
    """Why the module's declaration is not acceptable; empty when it is (or when it declares none)."""
    declared = parse_subjects(source)
    if declared is None:
        return []
    problems: list[str] = []
    if walks_repo(source):
        problems.append("the module walks the repository from a root")
    named = set(named_subjects(source))
    helpers = helper_closure(root, source)
    for name, text in helpers.items():
        if walks_repo(text):
            problems.append(f"helper {name} walks the repository from a root")
        named |= named_subjects(text)
    for rel, text in script_closure(root, [source, *helpers.values()]).items():
        named |= followed_subjects(rel, text)
    extra, missing = sorted(named - set(declared)), sorted(set(declared) - named)
    if extra:
        problems.append(f"names subject(s) {extra} it does not declare")
    if missing:
        problems.append(f"declares {missing} but never names that tree")
    return problems


def _claims(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _configures_build(path: str) -> bool:
    pure = PurePosixPath(path)
    if any(part in EVERYTHING_SEGMENTS for part in pure.parts):
        return True
    return any(fnmatch.fnmatch(pure.name, pat) for pat in EVERYTHING_NAMES)


def subjects_for_path(path: str) -> frozenset[str]:
    """The subjects a changed path selects; empty when no subject claims it (the caller fails closed)."""
    if _configures_build(path):
        return frozenset()
    return frozenset(s for s, roots in SUBJECT_ROOTS.items() if any(_claims(path, r) for r in roots))


def resolve_guard_subjects(changed: list[str]) -> tuple[frozenset[str], bool]:
    """``(selected subjects, everything)``. Any unclaimed path, or no path at all, selects every subject."""
    everything = frozenset(SUBJECT_ROOTS)
    if not changed:
        return everything, True
    selected: set[str] = set()
    for path in changed:
        claimed = subjects_for_path(path)
        if not claimed:
            return everything, True
        selected |= claimed
    return frozenset(selected), False


def module_runs(declared: tuple[str, ...] | None, selected: frozenset[str]) -> bool:
    """A global module always runs; a declared one runs when any of its subjects is selected."""
    return declared is None or bool(set(declared) & selected)
