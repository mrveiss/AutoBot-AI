# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An import inside a function must name something that exists (#24380, #24381).

Two older guards each stop short of it. ``first_party_imports_resolve_test.py`` checks the module only, and
only under a package that exists: ``from llm_manager import ...`` names a top-level module nobody has, so it
was never taken for first-party. ``first_party_symbols_bound_test.py`` checks names, but not inside function
bodies, and an ``ImportError`` handler exempts the site: ``from prompt_manager import prompt_manager`` was
both. The handler is what kept the route answering "success".

So, for every import inside a function body in ``autobot-backend/``:

* a first-party module must exist and bind the imported name, ``ImportError`` handler or not: a name this
  repository does not define is never an optional dependency;
* under ``api/`` and ``services/``, a module that is not first-party must be in the standard library or a
  declared distribution, unless an ``ImportError`` handler says it is optional.

And, anywhere in ``autobot-backend/`` and ``autobot_shared/``, a first-party module or name handed to
``optional_import`` (#24415) must exist: the call swallows the ``ImportError``, so the log forwarder's module
was missing on every installation and nothing said so.
"""

from __future__ import annotations

import ast
import functools
import sys
from pathlib import Path

import pytest
from repo_tests import cross_module_symbol_binding as xmod
from repo_tests._reach import declare
from repo_tests.embedded_python_dependency_declared_test import _is_declared

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_BACKEND = xmod.REPO_ROOT / "autobot-backend"
_EXTERNAL_CHECKED = ("api", "services")

#: Live defects this guard found and did not fix (#24407), as (file, module or module.name). None is an accepted
#: exception: each one fails every time it runs. Remove the entry with the fix.
_KNOWN_BROKEN = {
    ("services/command_extraction_service.py", "services.knowledge_base"),  # command search: owner's decision
    ("services/offline_speech.py", "pyttsx3"),  # declared in no requirements file
}


def _is_test_file(rel: Path) -> bool:
    return rel.name.endswith("_test.py") or rel.name.startswith("test_") or "tests" in rel.parts


def _product_files(root: Path) -> list[Path]:
    """The backend python files whose function bodies are swept."""
    backend = root / "autobot-backend"
    found = []
    for path in sorted(backend.rglob("*.py")):
        rel = path.relative_to(backend)
        if not xmod.SKIP.intersection(rel.parts) and not _is_test_file(rel):
            found.append(path)
    return found


def _tracked_backend_python(root: Path) -> list[str]:
    try:
        return tracked_paths(root, "autobot-backend/*.py")
    except EmptyEnumeration:
        return []


#: About half the tracked backend python is product code; the rest is tests.
REACH = declare(
    "deferred-import-swept-files",
    discover=_product_files,
    what="backend python files",
    min_fraction=0.4,
    reference=lambda root: len(_tracked_backend_python(root)),
    roots=("autobot-backend/",),
)


def _is_first_party(top: str) -> bool:
    if xmod.resolve_module(top) is not None:
        return True
    return not _is_declared(top) and any((root / top).is_dir() for root in xmod.ROOTS)


def _global_names(provider: Path) -> set[str]:
    """Names a function in *provider* declares ``global``, and so may create in the module."""
    tree = xmod.parse(provider)
    return {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names} if tree else set()


def _missing(module: str, names: list[str]) -> list[str]:
    """What of a first-party ``from module import names`` does not exist."""
    provider = xmod.resolve_module(module)
    if provider is None:
        namespace = any(root.joinpath(*module.split(".")).is_dir() for root in xmod.ROOTS)
        return [] if namespace else [module]
    bound, dynamic, submodules = xmod.provider_info(provider)
    if dynamic:
        return []
    known = bound | submodules | {"*"} | _global_names(provider)
    return [f"{module}.{name}" for name in names if name not in known]


def _deferred_sites(tree: ast.AST) -> list[tuple[ast.stmt, bool]]:
    """(import node, has an ImportError handler) for every import inside a function body."""
    sites: dict[int, tuple[ast.stmt, bool]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for found, guarded in _sites_in(node.body, False):
                sites[id(found)] = (found, guarded)
    return list(sites.values())


def _is_import_error_handler(handler: ast.ExceptHandler) -> bool:
    names = {node.id for node in ast.walk(handler.type) if isinstance(node, ast.Name)} if handler.type else set()
    return bool({"ImportError", "ModuleNotFoundError"} & names)


def _asks_for_the_spec(test: ast.expr) -> bool:
    return any(getattr(n, "attr", getattr(n, "id", "")) == "find_spec" for n in ast.walk(test))


def _sites_in(stmts: list, guarded: bool) -> list[tuple[ast.stmt, bool]]:
    found: list[tuple[ast.stmt, bool]] = []
    for node in stmts:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append((node, guarded))
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue  # walked on its own
        if isinstance(node, ast.If) and xmod.is_type_checking_test(node.test):
            found += _sites_in(node.orelse, guarded)
            continue
        inner = guarded or (isinstance(node, ast.Try) and xmod._optional_import_guard(node))
        inner = inner or (isinstance(node, ast.If) and _asks_for_the_spec(node.test))
        found += _sites_in(getattr(node, "body", []), inner)
        # An ``except ImportError`` body is the fallback: its package may be absent, a first-party name may not.
        for handler in getattr(node, "handlers", []):
            found += _sites_in(handler.body, guarded or _is_import_error_handler(handler))
        for case in getattr(node, "cases", []):
            found += _sites_in(case.body, guarded)
        found += _sites_in(getattr(node, "orelse", []), guarded)
        found += _sites_in(getattr(node, "finalbody", []), guarded)
    return found


def _offences(node: ast.stmt, guarded: bool, check_external: bool) -> list[str]:
    if isinstance(node, ast.Import):
        targets = [(alias.name, []) for alias in node.names]
    elif node.level or not node.module:
        return []
    else:
        targets = [(node.module, [alias.name for alias in node.names])]
    found: list[str] = []
    for module, names in targets:
        top = module.split(".")[0]
        if _is_first_party(top):
            found += _missing(module, names)
        elif check_external and not guarded and top not in sys.stdlib_module_names and not _is_declared(top):
            found.append(module)
    return found


@functools.lru_cache(maxsize=1)
def _sweep() -> tuple[list[tuple[str, str, int]], int]:
    """((file, missing target, line), ...) and the number of function-body imports looked at."""
    found: list[tuple[str, str, int]] = []
    seen = parsed = 0
    for path in REACH.examined(xmod.REPO_ROOT):
        rel = path.relative_to(_BACKEND)
        tree = xmod.parse(path)
        if tree is None:
            continue
        parsed += 1
        for node, guarded in _deferred_sites(tree):
            seen += 1
            for target in _offences(node, guarded, rel.parts[0] in _EXTERNAL_CHECKED):
                found.append((rel.as_posix(), target, node.lineno))
    REACH.completed(parsed, xmod.REPO_ROOT)
    return found, seen


def _optional_targets(tree: ast.AST) -> list[tuple[str, list[str], int]]:
    """(module, names, line) of every ``optional_import("module", [names])`` call with literal arguments."""
    targets = []
    for node in ast.walk(tree):
        if (
            not isinstance(node, ast.Call)
            or getattr(node.func, "id", getattr(node.func, "attr", "")) != "optional_import"
        ):
            continue
        if len(node.args) < 2 or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[1], ast.List):
            continue
        names = [item.value for item in node.args[1].elts if isinstance(item, ast.Constant)]
        targets.append((node.args[0].value, names, node.lineno))
    return targets


def _optional_offences(tree: ast.AST) -> list[tuple[str, int]]:
    return [
        (missing, line)
        for module, names, line in _optional_targets(tree)
        if _is_first_party(module.split(".")[0])
        for missing in _missing(module, names)
    ]


def test_every_first_party_optional_import_names_something_that_exists() -> None:
    offenders, seen = [], 0
    for root in (_BACKEND, xmod.REPO_ROOT / "autobot_shared"):
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root)
            tree = None if xmod.SKIP.intersection(rel.parts) or _is_test_file(rel) else xmod.parse(path)
            if tree is None:
                continue
            seen += len(_optional_targets(tree))
            offenders += [f"{root.name}/{rel.as_posix()}:{line}  {target}" for target, line in _optional_offences(tree)]
    assert seen >= 5, f"only {seen} optional_import calls seen; the walk is wrong"
    assert not offenders, "optional_import names a first-party module or name that does not exist:\n  " + "\n  ".join(
        offenders
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('optional_import("scripts.logging.log_forwarder", ["LogForwarder"])', ["scripts.logging.log_forwarder"]),
        ('optional_import("prompt_manager", ["prompt_manager"])', ["prompt_manager.prompt_manager"]),
        ('optional_import("prompt_manager", ["get_prompt_manager"])', []),
        ('optional_import("not_installed_extra", ["Thing"])', []),
    ],
    ids=["missing-module", "missing-name", "a-real-name", "third-party"],
)
def test_the_optional_import_detector(source: str, expected: list[str]) -> None:
    assert [target for target, _line in _optional_offences(ast.parse(source))] == expected


def test_the_sweep_reached_the_function_bodies() -> None:
    _, seen = _sweep()
    assert seen > 1000, f"only {seen} function-body imports seen; the walk is wrong"


def test_every_deferred_import_names_something_that_exists() -> None:
    found, _ = _sweep()
    offenders = [f"{rel}:{line}  {target}" for rel, target, line in found if (rel, target) not in _KNOWN_BROKEN]
    assert not offenders, (
        "these imports inside a function name a first-party module or name that does not exist, or (under "
        "api/ and services/) a package no requirements file declares. The first fails on every call and a "
        "handler can hide it; the second fails wherever the package is not installed: declare it, or guard "
        "the import with ImportError:\n  " + "\n  ".join(offenders)
    )


def test_every_listed_defect_is_still_there() -> None:
    found, _ = _sweep()
    fixed = _KNOWN_BROKEN - {(rel, target) for rel, target, _line in found}
    assert not fixed, f"fixed or moved, so remove from _KNOWN_BROKEN: {sorted(fixed)}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from llm_manager import get_llm_manager", ["llm_manager"]),
        (
            "try:\n        from prompt_manager import prompt_manager\n    except ImportError:\n        pass",
            ["prompt_manager.prompt_manager"],
        ),
        ("from prompt_manager import get_prompt_manager", []),
        ("try:\n        import not_installed_extra\n    except ImportError:\n        pass", []),
        ("try:\n        import os\n    except ImportError:\n        import not_installed_extra", []),
        ("if find_spec('not_installed_extra'):\n        import not_installed_extra", []),
        (
            "try:\n        import os\n    except ImportError:\n        from llm_manager_gone import x\n"
            "        from prompt_manager import prompt_manager",
            ["prompt_manager.prompt_manager"],
        ),
    ],
    ids=[
        "missing-top-level-module",
        "missing-name-behind-ImportError",
        "a-real-name",
        "optional-third-party",
        "inside-an-ImportError-handler",
        "behind-find_spec",
        "first-party-name-inside-an-ImportError-handler",
    ],
)
def test_the_detector_on_the_two_shapes_it_was_written_for(source: str, expected: list[str]) -> None:
    tree = ast.parse(f"def handler():\n    {source}\n")
    found = [t for node, guarded in _deferred_sites(tree) for t in _offences(node, guarded, check_external=True)]
    assert found == expected


def test_a_name_a_function_makes_global_counts(tmp_path: Path) -> None:
    provider = tmp_path / "provider.py"
    provider.write_text("def build():\n    global client\n    client = 1\n", encoding="utf-8")
    assert _global_names(provider) == {"client"}
