# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No handler swallows a bad project root without a ledgered verdict (#18101 AC6).

`autobot_shared.paths` raises `ProjectRootUndeterminable` rather than guess a root (#14544). That is only as
good as the callers: a `try: project_root() ... except Exception: pass` turns the refusal back into the silent
wrong-but-plausible answer the raise was written to end. Every handler that WOULD catch it is therefore listed
here with what it does instead, and a new one fails until it is.

A handler is ledgered when it can catch the error, either because
- it names `ProjectRootUndeterminable`, anywhere; or
- it is broad (`Exception`, `BaseException`, `RuntimeError` or a bare `except`) AND its `try` body calls a
  resolver directly: `project_root`, `infrastructure_dir`, `resolve_project_root`, `backend_templates_dir`,
  `install_base_dir` or `resolve_redis_mtls_paths`; or
- it is a `with contextlib.suppress(...)` that names the error or a broad class around such a call.
A handler whose last statement is an unconditional `raise`, with no `return`, `continue` or `break` before it, cannot
swallow and is not listed: an earlier conditional exit swallows on that path.

NOT SEEN, said here because a ledger cannot record what its detector never looks at: a handler around a call that
reaches a resolver INDIRECTLY (`ssot_value` catches `Exception` around `get_config()`, whose settings call
`project_root()`), and anything outside `_ROOTS`.

Each entry is `<path>::<function>[#n]`, mapped to `(verdict, reason)`. The verdict is one of `VERDICTS`; a
reason is what the handler does and why that is not a guess. A stale entry fails until it is deleted.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import keys_added_over_base
from repo_tests._reach import declare
from repo_tests.collected_test_model import TRY_NODES

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

#: The trees the two root-from-depth guards cover (`root_constant_single_source_18101_test._ROOTS`).
_ROOTS = (
    ".github",
    "autobot-backend",
    "autobot-infrastructure",
    "autobot-slm-backend",
    "autobot_shared",
    "debug",
    "pipeline-scripts",
    "scripts",
    "tools",
)

#: The resolvers that raise `ProjectRootUndeterminable` when no root can be placed.
RAISERS = frozenset(
    {
        "project_root",
        "infrastructure_dir",
        "resolve_project_root",
        "backend_templates_dir",
        "install_base_dir",
        "resolve_redis_mtls_paths",  # raises when the legacy cert layout is needed and no root can be placed
    }
)
_ERROR = "ProjectRootUndeterminable"
_BROAD = frozenset({"Exception", "BaseException", "RuntimeError"})

#: What a ledgered handler does with the refusal. None of them returns a guessed root.
VERDICTS = frozenset(
    {
        "RERAISES-UNLESS-NAMED",  # re-raises unless the caller named its own fallback root
        "NARROWS-SAFELY",  # the thing that needed a root is dropped, and dropping only shrinks trust or reach
        "DEGRADES-LOGGED",  # carries on without the root-relative part and logs a warning
        "FALLBACK-LOGGED",  # last-resort fallback, logged; no canonical answer exists to use instead
        "FAILS-LOGGED",  # the operation is reported as failed, with the cause logged; no path is substituted
        "SILENT-BY-DESIGN",  # no root is a legitimate "not here" answer for this question; nothing to report
    }
)

_UNDETERMINED_DROP = "no determinable root means the root-relative part is dropped; the rest of the answer stands"

LEDGER: dict[str, tuple[str, str]] = {
    "autobot-backend/api/codebase_analytics/endpoints/environment.py::_get_environment_analyzer": (
        "DEGRADES-LOGGED",
        "broad handler around the whole analyzer load: logs a warning with the error and returns None, which the "
        "endpoint reports as 'analyzer not available'; no path is substituted",
    ),
    "autobot-backend/plugin_paths.py::checkout_core_root": (
        "NARROWS-SAFELY",
        "returns None (no checkout plugin root) so only the install's own plugins_path stays a trusted root; "
        "a missing root can only shrink the trusted set, never name a phantom one (#18101)",
    ),
    "autobot-backend/services/permission_matcher.py::_load_rules": (
        "DEGRADES-LOGGED",
        "the broad handler already wrapped the whole rules load: logs an error and loads no rules, so the deny "
        "list is EMPTY (nothing is denied by rules until the root is placed); the project root only resolves a "
        "relative rules-file name, and no path is substituted",
    ),
    "autobot-backend/utils/error_catalog.py::_candidate_paths": (
        "DEGRADES-LOGGED",
        "logs a warning and skips the root-relative candidate; the three module-anchored candidates, the "
        "AUTOBOT_CODE_SOURCE infrastructure candidate (it needs no root, so it is still tried) and the built-in "
        "fallback catalog remain, so the loader still answers without a guessed install root",
    ),
    "autobot-backend/utils/error_catalog.py::_candidate_paths#1": (
        "DEGRADES-LOGGED",
        "the infrastructure candidate is dropped when there is no root AND no AUTOBOT_CODE_SOURCE (or it names a "
        "tree without the install fallback): logged at debug here, and the first handler already warned that no "
        "root was found; the AUTOBOT_CODE_SOURCE candidates are LOST in that case when the install base is also "
        "undeterminable",
    ),
    "autobot-infrastructure/shared/scripts/utilities/migrate_codebase_to_chromadb.py::connect_chromadb": (
        "FAILS-LOGGED",
        "the broad handler logs the cause and returns False, so the migration stops at the connection step; "
        "no data path is substituted for an undeterminable root",
    ),
    "autobot-infrastructure/shared/scripts/utilities/validate_chat_knowledge.py::test_frontend_components": (
        "FAILS-LOGGED",
        "the broad handler logs the cause and returns False, so the validation run reports the check as failed; "
        "no component path is substituted for an undeterminable root",
    ),
    "autobot-infrastructure/shared/tests/ci_cd_integration.py::execute_pipeline_stage": (
        "FAILS-LOGGED",
        "the broad handler logs the cause and returns a FAIL PipelineResult carrying the error text, so a bad "
        "project root fails the stage visibly and no working directory is guessed",
    ),
    "debug/debug_terminal_detailed.py::test_system_command_agent_direct": (
        "FAILS-LOGGED",
        "the broad handler logs the cause and returns False, so the direct test reports failure; the root only "
        "puts the backend on sys.path, and no path is substituted for an undeterminable root",
    ),
    "autobot_shared/paths.py::_root_or": (
        "RERAISES-UNLESS-NAMED",
        "returns the caller's explicit fallback_root, and re-raises when the caller named none",
    ),
    "autobot_shared/paths.py::install_base_dir": (
        "RERAISES-UNLESS-NAMED",
        "returns the caller's explicit when_undeterminable path, and re-raises when the caller named none",
    ),
    "autobot_shared/paths.py::_inside_the_code": (
        "SILENT-BY-DESIGN",
        "the question is 'is this cache path inside the code'; with no project root the checkout answer alone "
        "stands, and a cache path is never placed by this guess, only refused",
    ),
    "autobot_shared/paths.py::_checkout_key": (
        "SILENT-BY-DESIGN",
        "keys the shared cache as 'install' when neither git nor a project root places the code; a label, "
        "never a path that anything reads or writes through",
    ),
    "autobot_shared/redis_management/database_overrides.py::_env_file_values": (
        "DEGRADES-LOGGED",
        "logs a warning and reads no .env overrides (the process environment still applies); no file is guessed",
    ),
    "autobot_shared/redis_management/types.py::_base_dir": (
        "DEGRADES-LOGGED",
        "logs a warning and returns None, so the host-absolute yaml candidate is skipped; documented never-raises "
        "contract for an import-time caller",
    ),
    "autobot_shared/redis_management/types.py::_infrastructure_config_dir": (
        "DEGRADES-LOGGED",
        "logs a warning and returns None, so the infrastructure config yaml candidate is skipped; the remaining "
        "candidates (container, host-relative, host-absolute) are each existence-checked, and no depth guess is made",
    ),
}


def _names(handler: ast.ExceptHandler) -> set[str]:
    """Exception names a handler lists; `{"<bare>"}` for `except:`."""
    kind = handler.type
    if kind is None:
        return {"<bare>"}
    return {
        n.id if isinstance(n, ast.Name) else getattr(n, "attr", "")
        for n in ast.walk(kind)
        if isinstance(n, (ast.Name, ast.Attribute))
    }


def _calls_raiser(nodes: list[ast.stmt]) -> bool:
    for stmt in nodes:
        for call in ast.walk(stmt):
            if isinstance(call, ast.Call):
                func = call.func
                if (func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")) in RAISERS:
                    return True
    return False


_EXITS = (ast.Return, ast.Continue, ast.Break)


def _cannot_swallow(handler: ast.ExceptHandler) -> bool:
    """A handler that ends in an unconditional `raise` and exits no earlier lets the error through on every path."""
    exits = any(isinstance(n, _EXITS) for stmt in handler.body for n in ast.walk(stmt))
    return bool(handler.body) and isinstance(handler.body[-1], ast.Raise) and not exits


def _catches(names: set[str], body: list[ast.stmt]) -> bool:
    return _ERROR in names or (bool(names & (_BROAD | {"<bare>"})) and _calls_raiser(body))


def _would_catch(handler: ast.ExceptHandler, body: list[ast.stmt]) -> bool:
    return not _cannot_swallow(handler) and _catches(_names(handler), body)


def _suppresses(node: ast.With) -> bool:
    """A `with contextlib.suppress(<error or a broad class>)` around a resolver call swallows like a handler."""
    for item in node.items:
        call = item.context_expr
        if isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", "")) == "suppress":
            names = {
                n.id if isinstance(n, ast.Name) else n.attr
                for a in call.args
                for n in ast.walk(a)
                if isinstance(n, (ast.Name, ast.Attribute))
            }
            if _catches(names, node.body):
                return True
    return False


def _functions(tree: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    """(function name, node) for every function and method at any depth, plus the module as `<module>`."""
    yield "<module>", tree
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node


def _own_tries(fn: ast.AST) -> Iterator[ast.Try | ast.TryStar | ast.With]:
    """The `try`, `try/except*` and `with` statements of *fn* itself, not of a function nested in it."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (*TRY_NODES, ast.With)):
            yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.extend(ast.iter_child_nodes(node))


def _swallow_sites(node: ast.Try | ast.TryStar | ast.With) -> list[ast.AST]:
    """The handlers of a `try` that would catch a bad root, or the `with` itself when it suppresses one."""
    if isinstance(node, ast.With):
        return [node] if _suppresses(node) else []
    return [handler for handler in node.handlers if _would_catch(handler, node.body)]


def swallowing_handlers(source: str, rel: str = "m.py") -> list[str]:
    """Ledger keys (`<rel>::<function>[#n]`) of every handler that would catch a bad project root."""
    found: list[str] = []
    for name, fn in _functions(parse_cache.parse(source)):
        hits = [site for node in sorted(_own_tries(fn), key=lambda t: t.lineno) for site in _swallow_sites(node)]
        found.extend(f"{rel}::{name}" + (f"#{i}" if i else "") for i, _ in enumerate(hits))
    return found


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [r for r in tracked if r.endswith(".py") and not is_test_filename(r.rsplit("/", 1)[-1])]


REACH = declare(
    "root-unswallowed-handler-scan",
    discover=_population,
    what="non-test tracked python",
    roots=_ROOTS,
    # pinned: a guard new in its PR cannot be measured at the base (#19676); 4540 live, window 3940..4540, mid-window
    floor=4240,
    growth=600,
)


@functools.lru_cache(maxsize=1)
def _detected() -> frozenset[str]:
    found: set[str] = set()
    for rel in REACH.examined(repo_root()):
        text = (repo_root() / rel).read_text(encoding="utf-8")
        if ("except" in text or "suppress" in text) and any(name in text for name in RAISERS | {_ERROR}):
            found.update(swallowing_handlers(text, rel))
    return frozenset(found)


def test_no_unledgered_handler_can_swallow_a_bad_project_root() -> None:
    new = sorted(_detected() - set(LEDGER))
    assert not new, (
        f"#18101 AC6: {new} catch ProjectRootUndeterminable (by name, or broadly around a root resolver). Let it "
        "propagate, or log and drop only the root-relative part, and ledger the handler with its verdict and reason."
    )


def test_every_ledger_entry_still_matches_and_carries_a_verdict_and_reason() -> None:
    stale = sorted(set(LEDGER) - _detected())
    assert not stale, f"#18101 AC6: ledger entries whose handler is gone or changed; delete them: {stale}"
    bad = sorted(k for k, (verdict, why) in LEDGER.items() if verdict not in VERDICTS or len(why.strip()) < 20)
    assert not bad, f"#18101 AC6: ledger entries without a known verdict and a real reason: {bad}"


def test_the_ledger_is_initialised_once_and_never_added_to_against_the_base() -> None:
    added = keys_added_over_base(repo_root(), "repo_tests/root_unswallowed_18101_test.py", "LEDGER", LEDGER)
    assert not added, f"#18101 AC6: handlers ledgered after the census was introduced: {added}; let it propagate."


def test_the_two_swallows_that_were_silent_now_log() -> None:
    """`database_overrides` and `redis_management.types` dropped the error with no trace (#18101)."""
    for rel in ("autobot_shared/redis_management/database_overrides.py", "autobot_shared/redis_management/types.py"):
        tree = parse_cache.parse((repo_root() / rel).read_text(encoding="utf-8"))
        handlers = [h for h in ast.walk(tree) if isinstance(h, ast.ExceptHandler) and _ERROR in _names(h)]
        assert handlers, f"{rel}: lost the handler this control pins"
        for handler in handlers:
            logged = any(
                isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "warning"
                for stmt in handler.body
                for c in ast.walk(stmt)
            )
            assert logged, f"{rel}:{handler.lineno}: the handler swallows ProjectRootUndeterminable without a warning"


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        (
            "known-bad: broad handler around project_root",
            "def f():\n    try:\n        return project_root()\n    except Exception:\n        return None\n",
            ["m.py::f"],
        ),
        (
            "known-bad: bare except around infrastructure_dir",
            "def f():\n    try:\n        x = infrastructure_dir()\n    except:\n        pass\n",
            ["m.py::f"],
        ),
        (
            "known-bad: RuntimeError around an attribute call",
            "def f():\n    try:\n        paths.install_base_dir()\n    except RuntimeError:\n        pass\n",
            ["m.py::f"],
        ),
        (
            "known-bad: the error by name needs no direct call",
            "def f(resolve):\n    try:\n        return resolve()\n    except ProjectRootUndeterminable:\n        return None\n",
            ["m.py::f"],
        ),
        (
            "known-bad: qualified name in a tuple",
            "def f():\n    try:\n        pass\n    except (OSError, paths.ProjectRootUndeterminable):\n        pass\n",
            ["m.py::f"],
        ),
        (
            "known-bad: two handlers in one function are two entries",
            "def f():\n    try:\n        project_root()\n    except Exception:\n        pass\n"
            "    try:\n        project_root()\n    except Exception:\n        pass\n",
            ["m.py::f", "m.py::f#1"],
        ),
        (
            "known-bad: a broad except* around project_root",
            "def f():\n    try:\n        return project_root()\n    except* Exception:\n        return None\n",
            ["m.py::f"],
        ),
        (
            "known-good: a narrow except* around project_root",
            "def f():\n    try:\n        return project_root()\n    except* OSError:\n        return None\n",
            [],
        ),
        (
            "known-good: a narrow handler around project_root",
            "def f():\n    try:\n        return project_root()\n    except OSError:\n        return None\n",
            [],
        ),
        (
            "known-good: a broad handler with no resolver in the body",
            "def f():\n    try:\n        return open('x')\n    except Exception:\n        return None\n",
            [],
        ),
        (
            "known-good: an unconditional re-raise cannot swallow",
            "def f():\n    try:\n        return project_root()\n    except Exception as exc:\n        log(exc)\n        raise\n",
            [],
        ),
        (
            "known-bad: a raise at the end does not cover an earlier conditional return",
            "def f(x):\n    try:\n        return project_root()\n    except Exception:\n        if x:\n            return None\n        raise\n",
            ["m.py::f"],
        ),
        (
            "known-bad: contextlib.suppress around a resolver",
            "def f():\n    with contextlib.suppress(Exception):\n        return project_root()\n",
            ["m.py::f"],
        ),
        (
            "known-bad: suppress naming the error needs no direct call",
            "def f(g):\n    with suppress(ProjectRootUndeterminable):\n        g()\n",
            ["m.py::f"],
        ),
        (
            "known-bad: resolve_redis_mtls_paths is a raiser",
            "def f():\n    try:\n        return resolve_redis_mtls_paths()\n    except Exception:\n        return None\n",
            ["m.py::f"],
        ),
        (
            "known-good: suppress of a narrow error",
            "def f():\n    with contextlib.suppress(OSError):\n        return project_root()\n",
            [],
        ),
        (
            "known-good: suppress of a broad error with no resolver inside",
            "def f():\n    with contextlib.suppress(Exception):\n        return open('x')\n",
            [],
        ),
        (
            "known-good: a plain with is not a handler",
            "def f():\n    with ctx():\n        return project_root()\n",
            [],
        ),
        (
            "known-good: no handler at all",
            "def f():\n    return project_root()\n",
            [],
        ),
    ],
)
def test_the_detector_has_known_bad_and_known_good_controls(label: str, source: str, expected: list[str]) -> None:
    assert swallowing_handlers(source) == expected, label
