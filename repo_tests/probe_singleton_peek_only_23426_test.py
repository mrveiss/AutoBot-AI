# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A health probe never BUILDS a singleton: it is handed a ``peek`` (#23426).

``/api/system/health`` runs every probe under a 2 s ``wait_for`` that cancels the waiter, not the work. The
``search`` probe awaited a lazy getter, so each ~62 s poll started another multi-GB NPU-engine build (41
starts, 0 completions in one log). The class rule is that a probe reads state only.

Every ``register_singleton_probe(name, X)`` / ``probe_singleton(name, X)`` call in production code must pass
as ``X`` either ``<getter>.peek`` (the attribute every ``singleton_factory`` factory carries) or a
``peek_module_slot("<module>", "<attr>")`` call for a hand-rolled getter, whose ``<attr>`` must be assigned
at module level in ``<module>``. The registration itself also refuses an unmarked callable at import
(``api/system_health.py::_require_peek``); this guard keeps the call sites honest without importing them.

Test files and ``api/system_health.py`` (which defines the helpers and forwards its own parameter) are
not production registrations and are excluded from the sweep.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = (
    "autobot-backend",
    "autobot-infrastructure",
    "autobot-npu-worker",
    "autobot-slm-backend",
    "autobot_shared",
    "libs",
    "plugins",
    "scripts",
    "tools",
)
_CALLEES = frozenset({"register_singleton_probe", "probe_singleton"})
_DEFINER = "autobot-backend/api/system_health.py"
_SLOT_PEEK = "peek_module_slot"
#: Where a dotted module name from ``peek_module_slot`` can live: the backend import root, else the repo root.
_MODULE_HOMES = ("autobot-backend", "")


def _is_test_path(rel: str) -> bool:
    base = rel.rsplit("/", 1)[-1]
    return is_test_filename(base, include_js=False) or "test_support" in base or "/tests/" in f"/{rel}"


def _callee(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def probe_calls(source: str) -> list[ast.Call]:
    """Every ``register_singleton_probe(...)`` / ``probe_singleton(...)`` call in *source*."""
    tree = parse_cache.parse(source)
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _callee(n) in _CALLEES]


def _second_argument(call: ast.Call) -> ast.AST | None:
    if len(call.args) >= 2:
        return call.args[1]
    return next((kw.value for kw in call.keywords if kw.arg == "peek"), None)


def _module_level_names(source: str) -> set[str]:
    """Names assigned (plain or annotated) at the top level of a module."""
    names: set[str] = set()
    for node in parse_cache.parse(source).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        else:
            targets = [node.target] if isinstance(node, ast.AnnAssign) else []
        names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _module_source(module: str, root: Path) -> str | None:
    rel = module.replace(".", "/") + ".py"
    for home in _MODULE_HOMES:
        path = root / home / rel
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return None


def _slot_problem(arg: ast.Call, root: Path) -> str | None:
    """Why a ``peek_module_slot(...)`` argument is not a valid slot peek, or None."""
    consts = [a.value for a in arg.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
    if len(consts) != 2 or len(arg.args) != 2:
        return "peek_module_slot needs two string literals (module, attribute)"
    module, attr = consts
    source = _module_source(module, root)
    if source is None:
        return f"peek_module_slot module {module!r} not found under the repo"
    if attr not in _module_level_names(source):
        return f"{module} assigns no module-level {attr!r}"
    return None


def problem_with(call: ast.Call, root: Path) -> str | None:
    """Why this probe registration is not peek-only, or None when it is."""
    arg = _second_argument(call)
    if isinstance(arg, ast.Attribute) and arg.attr == "peek" and isinstance(arg.value, ast.Name):
        return None
    if isinstance(arg, ast.Call) and _callee(arg) == _SLOT_PEEK:
        return _slot_problem(arg, root)
    return "second argument must be `<getter>.peek` or `peek_module_slot(module, attr)`"


def violations(source: str, root: Path) -> list[tuple[int, str]]:
    return [(c.lineno, p) for c in probe_calls(source) if (p := problem_with(c, root))]


def _discover(root: Path) -> list[str]:
    """``path:line`` of every production probe registration."""
    try:
        paths = tracked_paths(root, *(f"{r}/*.py" for r in _ROOTS))
    except EmptyEnumeration:
        return []
    sites: list[str] = []
    for rel in paths:
        if rel == _DEFINER or _is_test_path(rel):
            continue
        text = (root / rel).read_text(encoding="utf-8")
        if any(name in text for name in _CALLEES):
            sites.extend(f"{rel}:{c.lineno}" for c in probe_calls(text))
    return sites


#: 9 production registrations when this guard landed (#23426); growth leaves room for the next probes.
PROBE_SITES = declare(
    "probe-singleton-peek-only-23426",
    discover=_discover,
    floor=9,
    growth=6,
    what="production register_singleton_probe / probe_singleton call sites (path:line, #23426)",
)


def _violations_of(source: str) -> list[int]:
    return [line for line, _ in violations(source, _ROOT)]


def test_control_strings_are_detected():
    """The detector must flag the getter shapes and pass the peek shapes."""
    assert _violations_of('register_singleton_probe("a", get_x)') == [1]
    assert _violations_of('register_singleton_probe("a", get_x, async_getter=True)') == [1]
    assert _violations_of('probe_singleton("a", lambda: x)') == [1]
    assert _violations_of('register_singleton_probe("a", get_x())') == [1]
    assert _violations_of('register_singleton_probe("a", get_x.peek)') == []
    assert _violations_of('mod.register_singleton_probe("a", peek=get_x.peek)') == []
    assert _violations_of('probe_singleton("a", get_x.peek, data_callback=cb)') == []


def test_a_slot_peek_must_name_a_module_level_slot_that_exists():
    ok = 'register_singleton_probe("a", peek_module_slot("api.vision", "_screen_analyzer"))'
    assert _violations_of(ok) == []
    assert _violations_of('register_singleton_probe("a", peek_module_slot("api.vision", "_renamed"))') == [1]
    assert _violations_of('register_singleton_probe("a", peek_module_slot("no.such.module", "_x"))') == [1]
    assert _violations_of('register_singleton_probe("a", peek_module_slot("api.vision", attr))') == [1]


def test_the_sweep_reaches_the_known_registrations():
    """Vacuity floor: an empty scan (wrong root, wrong suffix) must not pass as a clean tree."""
    PROBE_SITES.examined(_ROOT)


def test_every_production_probe_registration_is_peek_only():
    offenders: list[str] = []
    checked = 0
    for rel in sorted({site.rsplit(":", 1)[0] for site in PROBE_SITES.examined(_ROOT)}):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        checked += len(probe_calls(text))
        offenders += [f"{rel}:{line}: {why}" for line, why in violations(text, _ROOT)]
    PROBE_SITES.completed(checked)
    assert not offenders, "a health probe must read state via .peek, never build the singleton (#23426):\n  " + (
        "\n  ".join(offenders)
    )
