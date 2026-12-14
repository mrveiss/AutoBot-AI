# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Regression tests for the llc.scheduler split import policy (#13332).

``llc/scheduler/__init__.py`` had the same eager-import-everything shape that
#13057 fixed for ``llc/services/__init__.py``, but it could not take the same
fix wholesale: Celery's ``autodiscover_tasks([... "llc.scheduler.celery_tasks"],
related_name=None)`` imports that one module and nothing else, so the
``@shared_task`` decorators of the scheduler task modules only run because
``llc.scheduler.celery_tasks`` imports them (GH#12318, #19642).

That is the trap #13332 names explicitly: **a test that only checks import
isolation would pass while breaking Celery.** A PEP 562 conversion of the task
modules makes every isolation assertion in this file greener, and silently
unregisters two beat jobs — the worker then logs "Received unregistered task of
type ..." and drops them, which is the exact defect #12318 fixed.

So this module asserts both halves against each other:

  * the *eager* half — the task modules are imported by ``llc.scheduler.celery_tasks``, and
    their beat names resolve to real callables in the Celery registry;
  * the *lazy* half — package import pulls in nothing else, and in particular
    never reaches ``llm_shared`` (PyTorch/CUDA probing at import) or ``llc.kb``.

Making either half pass by weakening the other fails this module.
"""

import ast
import sys
import textwrap

import pytest
from repo_tests._paths import repo_root

from tests.helpers._fresh_interpreter import assert_import_leaks_nothing, run_fresh

# Names a package import of llc.scheduler must never load (#13332).
_SCHEDULER_PREFIX = "llc.scheduler"
_CELERY_TASKS_MODULE = "llc.scheduler.celery_tasks"
_SCHEDULER_DIR = repo_root() / "autobot-backend" / "llc" / "scheduler"
_BLOCKED_PREFIXES = ("llm_shared", "llc.kb")

# The modules whose eager import Celery task registration depends on, and the
# beat task name each one registers (celery_app.py beat_schedule). A new task
# module must be added HERE as well as to llc/scheduler/celery_tasks.py (#19642):
# the registration test below asserts celery_tasks imports every module listed
# here, so a module listed here cannot quietly stop registering, and the AST
# completeness guard fails if a @shared_task module is missing from celery_tasks.
_EAGER_TASK_MODULES = {
    "llc.scheduler.attachment_file_sweep": "llc.scheduler.attachment_file_sweep.run_attachment_file_sweep",
    "llc.scheduler.legacy_email_audit": "llc.scheduler.legacy_email_audit.run_legacy_email_audit",
    "llc.scheduler.project_disposal_sweep": "llc.scheduler.project_disposal_sweep.run_disposal_sweep",
    "llc.scheduler.sprint_autoclose": "llc.scheduler.sprint_autoclose.run_daily_check",
    "llc.scheduler.stalled_run_sweep": "llc.scheduler.stalled_run_sweep.run_stalled_run_sweep",
    "llc.scheduler.trigger_secret_audit": "llc.scheduler.trigger_secret_audit.run_trigger_secret_audit",  # pragma: allowlist secret
    "llc.scheduler.workspace_lease_sweep": "llc.scheduler.workspace_lease_sweep.run_workspace_lease_sweep",
}

# Scheduler classes that must NOT be imported by package import (PEP 562).
_LAZY_SUBMODULES = {
    "llc.scheduler.base",
    "llc.scheduler.budget_watchdog",
    "llc.scheduler.liveness_monitor",
    "llc.scheduler.session_checkpointer",
}


@pytest.fixture
def isolated_llc_scheduler():
    """Force a fresh import of llc.scheduler* then restore the originals.

    Save-and-restore rather than drop-and-forget, for the reason documented on
    the sibling fixture in ``llc/services/lazy_import_test.py``: handing later
    tests re-executed module and class objects silently breaks ``isinstance``
    checks and any ``unittest.mock.patch`` target resolved before this ran.

    Scoped to ``llc.scheduler`` only — deliberately not ``llc.kb``/``llc.services``,
    whose fresh import has its own unrelated order-dependent fragility.
    """
    saved = {name: mod for name, mod in sys.modules.items() if name.startswith(_SCHEDULER_PREFIX)}
    for name in saved:
        del sys.modules[name]
    try:
        yield
    finally:
        for name in list(sys.modules):
            if name.startswith(_SCHEDULER_PREFIX) and name not in saved:
                del sys.modules[name]
        sys.modules.update(saved)


# ---------------------------------------------------------------------------
# The eager half — Celery registration must survive the laziness (GH#12318)
# ---------------------------------------------------------------------------


def test_celery_tasks_imports_every_shared_task_module(isolated_llc_scheduler) -> None:
    """Importing ``llc.scheduler.celery_tasks`` must import every @shared_task module.

    This is the assertion that makes the lazy half safe. Converting either task
    module to a lazy attribute would leave every isolation test in this file
    passing while beat silently dispatched to an unregistered task.
    """
    import llc.scheduler.celery_tasks  # noqa: F401

    missing = sorted(name for name in _EAGER_TASK_MODULES if name not in sys.modules)
    assert not missing, (
        f"llc/scheduler/celery_tasks.py no longer imports {missing!r}. "
        "Celery autodiscovery imports only celery_tasks, so their "
        "@shared_task decorators never run and beat dispatches to a worker that "
        "drops the job as 'Received unregistered task of type ...' (GH#12318)."
    )


def test_beat_task_names_resolve_to_real_callables(isolated_llc_scheduler) -> None:
    """Each llc.scheduler beat name must resolve to a callable Celery task.

    Presence of a key is not the same as a dispatchable job, so this asserts the
    registry entry is callable and carries a ``run`` — an entry that existed but
    could not be executed would still drop the job at dispatch time.
    """
    import llc.scheduler.celery_tasks  # noqa: F401

    celery_app_mod = sys.modules.get("celery_app")
    assert celery_app_mod is not None, "celery_app module missing — check conftest.py"
    registry = celery_app_mod.celery_app.tasks

    for module_name, task_name in _EAGER_TASK_MODULES.items():
        assert task_name in registry, f"{task_name!r} (from {module_name}) is not registered on the Celery app"
        task = registry[task_name]
        assert callable(task), f"{task_name!r} is registered but not callable: {task!r}"
        assert callable(getattr(task, "run", None)), f"{task_name!r} has no callable .run: {task!r}"


# ---------------------------------------------------------------------------
# The lazy half — package import must not boot the world (#13332)
# ---------------------------------------------------------------------------


def test_package_import_does_not_import_llm_shared_or_llc_kb() -> None:
    """Acceptance criterion (#13332, #21596): importing llc.scheduler.celery_tasks (the
    heaviest import the package has) must not reach the LLM/vector stack.

    Run in a FRESH interpreter. The earlier in-process version removed only the
    ``llc.scheduler.*`` modules from ``sys.modules`` and refused new imports of
    the blocked names through a meta-path finder -- but a module already loaded
    by an earlier test is never re-imported, so the finder never saw it and the
    test passed while the package reached both stacks:

        llc.scheduler -> workspace_lease_sweep -> llc.services.approval
            -> llc.kb.decision_log (and the llc.kb package __init__)
        llc.services.approval -> approval_hooks -> agent_hire_service
            -> accessors -> budget -> llm_shared.pricing.sync_cache
            (llm_shared/__init__ probes PyTorch/CUDA)

    A fresh process has nothing cached, so sys.modules after the import is the
    complete set of modules the package import reaches.
    """
    assert_import_leaks_nothing(f"import {_CELERY_TASKS_MODULE}", _BLOCKED_PREFIXES)


def _parse_module(path):  # noqa: ANN001, ANN202
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _module_file(name: str):  # noqa: ANN202
    """The backend source file that ``import name`` runs, or ``None`` for anything not in the backend."""
    base = repo_root() / "autobot-backend" / name.replace(".", "/")
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _is_type_checking(test: ast.expr) -> bool:
    """``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``: an ``if`` on it has no runtime body."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _runtime_nodes(body: list):  # noqa: ANN202
    """Every statement that runs at import: module level, ``if``/``try``/``with``/loop/``match`` arms, class bodies.

    Function bodies are not entered. A ``TYPE_CHECKING`` arm is skipped; only its ``else`` runs.
    """
    for node in body:
        yield node
        if isinstance(node, ast.If):
            inner = node.orelse if _is_type_checking(node.test) else node.body + node.orelse
        elif isinstance(node, ast.Try):
            inner = node.body + node.orelse + node.finalbody + [n for h in node.handlers for n in h.body]
        elif isinstance(node, (ast.With, ast.AsyncWith, ast.ClassDef)):
            inner = node.body
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            inner = node.body + node.orelse
        elif isinstance(node, ast.Match):
            inner = [n for case in node.cases for n in case.body]
        else:
            continue
        yield from _runtime_nodes(inner)


def _lazy_attrs(tree: ast.Module) -> dict[str, str]:
    """The package's PEP 562 ``_LAZY_ATTRS`` literal (name -> submodule), ``{}`` if it has none."""
    for node in tree.body:
        target = (
            node.target
            if isinstance(node, ast.AnnAssign)
            else (node.targets[0] if isinstance(node, ast.Assign) else None)
        )
        if isinstance(target, ast.Name) and target.id == "_LAZY_ATTRS" and isinstance(node.value, ast.Dict):
            return ast.literal_eval(node.value)
    return {}


def _bound_names(tree: ast.Module) -> set[str]:
    """Names a module binds at import: imports, defs, classes and plain assignments."""
    names: set[str] = set()
    for node in _runtime_nodes(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _resolve_from_name(module: str, name: str) -> str | None:
    """The backend module that ``from module import name`` loads, ``None`` when *name* is an object.

    A submodule file wins; then the package's lazy ``_LAZY_ATTRS`` map (PEP 562). A name that is
    neither, and that the package ``__init__`` does not bind, is a lost edge: fail, never drop it.
    """
    if _module_file(f"{module}.{name}"):
        return f"{module}.{name}"
    path = _module_file(module)
    if path is None or path.name != "__init__.py":
        return None
    tree = _parse_module(path)
    lazy = _lazy_attrs(tree)
    if name in lazy:
        return f"{module}.{lazy[name]}"
    assert name in _bound_names(
        tree
    ), f"unresolved import `from {module} import {name}`: no module, lazy entry or binding"
    return None


def _import_edges(node: ast.AST, package: str) -> set[str]:
    """Absolute module names one import statement loads (``from . import x`` adds ``pkg.x``, not ``pkg``)."""
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    parts = package.split(".")
    base = parts[: len(parts) - (node.level - 1)] if node.level else []
    module = ".".join(base + ([node.module] if node.module else []))
    found = {module} if node.module else set()
    resolved = (_resolve_from_name(module, alias.name) for alias in node.names)
    return found | {name for name in resolved if name}


def _reachable_modules(start: str) -> set[str]:
    """Every backend module *start* reaches through import-time imports, read statically.

    Parent-package ``__init__`` files are not followed: Python runs them for any submodule, which is
    the eager half this test is not about. What is asked is whether ``start``'s OWN import chain
    names the sweep or ``workspace_lease``.
    """
    seen: set[str] = set()
    todo = [start]
    while todo:
        name = todo.pop()
        path = _module_file(name)
        if name in seen or path is None:
            continue
        seen.add(name)
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in _runtime_nodes(_parse_module(path).body):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                todo.extend(_import_edges(node, package))
    return seen


def test_run_status_does_not_import_the_stalled_run_sweep() -> None:
    """``run_status`` never reaches the stalled-run sweep or ``workspace_lease`` (#19642).

    The static complement of ``test_run_status_imports_without_celery``: the import edges are read from source,
    nothing executed or reloaded (#22946). The stall deadline it needs comes from the leaf
    ``llc.services.run_liveness``.
    """
    reached = _reachable_modules("llc.scheduler.run_status")
    assert "llc.services.run_liveness" in reached, "the walk did not reach the leaf; the resolver is broken"
    forbidden = {"llc.scheduler.stalled_run_sweep", "llc.services.workspace_lease"}
    assert not reached & forbidden, f"run_status reaches {sorted(reached & forbidden)} through its imports"


def test_package_import_does_not_import_the_scheduler_classes(isolated_llc_scheduler) -> None:
    """Package import must pull in no submodule at all: tasks live in celery_tasks (#19642)."""
    import llc.scheduler  # noqa: F401

    imported = {m for m in sys.modules if m.startswith(_SCHEDULER_PREFIX + ".")}
    unexpected = imported
    assert not unexpected, f"importing llc.scheduler eagerly pulled in unrelated submodules: {sorted(unexpected)}"


def test_lazy_attribute_resolves_and_caches(isolated_llc_scheduler) -> None:
    """__getattr__ resolves __all__ names on first access and caches them."""
    import llc.scheduler as pkg

    assert "BudgetWatchdog" not in pkg.__dict__
    from llc.scheduler import BudgetWatchdog

    assert pkg.__dict__["BudgetWatchdog"] is BudgetWatchdog, "must cache on the package module"
    assert pkg.BudgetWatchdog is BudgetWatchdog


def test_every_lazy_submodule_is_reachable_only_on_attribute_access(isolated_llc_scheduler) -> None:
    """Each lazily-mapped class imports exactly its own submodule on access."""
    import llc.scheduler as pkg

    for name, submodule in pkg._LAZY_ATTRS.items():
        target = f"{_SCHEDULER_PREFIX}.{submodule}"
        assert target in _LAZY_SUBMODULES | set(_EAGER_TASK_MODULES), f"unexpected lazy target {target!r}"
        assert getattr(pkg, name) is not None
        assert target in sys.modules, f"accessing {name!r} did not import {target!r}"


def test_unknown_attribute_raises_attribute_error(isolated_llc_scheduler) -> None:
    import llc.scheduler as pkg

    with pytest.raises(AttributeError):
        pkg.DoesNotExist  # noqa: B018


def test_all_exported_names_are_resolvable(isolated_llc_scheduler) -> None:
    """Every name the eager __init__ used to export must still resolve, so any
    existing ``from llc.scheduler import X`` call site keeps working."""
    import llc.scheduler as pkg

    for name in pkg.__all__:
        assert getattr(pkg, name) is not None


# ---------------------------------------------------------------------------
# #19642 AC2: importing a plain submodule must not load celery
# ---------------------------------------------------------------------------

_NO_CELERY_SCRIPT = textwrap.dedent("""
    import importlib.abc
    import sys

    class _BlockCelery(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "celery" or name.startswith("celery."):
                raise ModuleNotFoundError(f"No module named {name!r}", name=name)
            return None

    sys.meta_path.insert(0, _BlockCelery())
    import llc.scheduler.run_status  # noqa: F401

    print([m for m in sys.modules if m == "celery" or m.startswith("celery.")])
    """)


def test_run_status_imports_without_celery() -> None:
    """``import llc.scheduler.run_status`` must work with celery uninstallable and load none of it (#19642).

    Fresh interpreter, with a finder at ``sys.meta_path[0]`` that raises ``ModuleNotFoundError`` for celery,
    so a celery import anywhere in the chain fails the child. Deliberately celery only: the chain
    legitimately loads redis.
    """
    result = run_fresh(_NO_CELERY_SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "[]", f"run_status loaded celery modules: {result.stdout}\n{result.stderr}"


def _imports_shared_task(tree: ast.AST) -> bool:
    """True when the module references ``shared_task`` as an import or a name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "shared_task" for a in node.names):
            return True
        if isinstance(node, ast.Name) and node.id == "shared_task":
            return True
    return False


def _relative_import_targets(tree: ast.Module) -> set[str]:
    """Submodule names imported with ``from .x import ...`` at module level."""
    return {n.module for n in tree.body if isinstance(n, ast.ImportFrom) and n.level == 1 and n.module}


def test_every_shared_task_module_is_imported_by_celery_tasks() -> None:
    """A scheduler module using ``shared_task`` that ``celery_tasks`` forgets is never registered (GH#12318)."""
    task_modules = {
        path.stem
        for path in _SCHEDULER_DIR.glob("*.py")
        if not path.name.endswith("_test.py")
        and not path.name.startswith("test_")
        and path.stem != "celery_tasks"
        and _imports_shared_task(_parse_module(path))
    }
    assert task_modules, "the scan found no shared_task modules; the detector is broken"
    imported = _relative_import_targets(_parse_module(_SCHEDULER_DIR / "celery_tasks.py"))
    missing = sorted(task_modules - imported)
    assert not missing, f"llc/scheduler/celery_tasks.py does not import {missing}: beat would drop them as unregistered"
