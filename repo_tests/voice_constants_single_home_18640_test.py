# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No voice module defines a constant the SSOT owns (#18640).

``voice_processing/constants.py`` used to define empty placeholders (``HIGH_RISK_INTENTS = []``,
``NUMBER_RE = None``) next to the real values in ``autobot_shared``, so the voice safety gate ran on stubs.
The rule: a voice module may RE-EXPORT an owned name (a bare name on the right-hand side that is itself imported
from an SSOT module) but never assign it a value of its own: ``HIGH_RISK_INTENTS = _EMPTY`` is a placeholder too.
``HIGH_RISK_COMMAND_TYPES`` is the one name the SSOT does not own (it holds the names; the enum lives in the voice
package), so it is guarded everywhere except its single derivation in ``voice_processing/constants.py``. Sources are parsed with ``ast``, not imported, so the guard does not execute the code it reads.

What it cannot see: a constant defined under a different name, or defined inside a function or class body. It does
see module-level control flow (if/try/with/for/while) and ends an alias's SSOT provenance when it is rebound.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root

_ROOT = repo_root()
_OWNERS = (
    _ROOT / "autobot_shared" / "ssot_constants.py",
    _ROOT / "autobot_shared" / "ssot_voice_constants.py",
)
_VOICE_ROOTS = (
    _ROOT / "autobot-backend" / "voice_processing",
    _ROOT / "autobot-backend" / "voice_processing_system.py",
    _ROOT / "autobot-backend" / "voice_interface.py",
)
#: Only the names the voice package re-exported as placeholders; the SSOT owns thousands of unrelated names.
_VOICE_NAMES = frozenset(
    {
        "APP_PATTERNS_RE",
        "AUTOMATION_INTENT_PATTERNS",
        "CONTEXT_DEPENDENT_INTENTS",
        "DIRECTION_RE",
        "HIGH_RISK_COMMAND_TYPES",
        "HIGH_RISK_INTENTS",
        "NAVIGATION_INTENT_PATTERNS",
        "NUMBER_RE",
        "QUERY_INTENT_PATTERNS",
        "QUOTED_TEXT_RE",
        "SCREEN_STATE_INTENTS",
        "URL_RE",
        "match_intent_from_patterns",
    }
)
#: Guarded names the SSOT does not own, with the one file allowed to define each.
_DERIVED_HOMES = {"HIGH_RISK_COMMAND_TYPES": _ROOT / "autobot-backend" / "voice_processing" / "constants.py"}
_SSOT_MODULE_PREFIX = "autobot_shared.ssot"


def _module_names(tree: ast.Module) -> set[str]:
    """Names bound at module level by assignment or ``def``."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            names.add(node.target.id)
    return names


def _owned_names() -> set[str]:
    owned: set[str] = set()
    for path in _OWNERS:
        owned |= _module_names(ast.parse(path.read_text(encoding="utf-8")))
    return (owned | set(_DERIVED_HOMES)) & _VOICE_NAMES


_TRY_NODES = tuple(n for n in (ast.Try, getattr(ast, "TryStar", None)) if n is not None)


def _module_level_statements(body: list[ast.stmt]):
    """Statements that run at import, in source order: descends into if/try/with/for/while, never def/class bodies."""
    for node in body:
        yield node
        if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, *_TRY_NODES)):
            yield from _module_level_statements(node.body)
            yield from _module_level_statements(getattr(node, "orelse", []))
            for handler in getattr(node, "handlers", []):
                yield from _module_level_statements(handler.body)
            yield from _module_level_statements(getattr(node, "finalbody", []))
        if isinstance(node, ast.Match):
            for case in node.cases:
                yield from _module_level_statements(case.body)


def _rebound_names(node: ast.stmt) -> set[str]:
    """Names a statement binds, which ends any SSOT provenance they held."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {(a.asname or a.name).split(".")[0] for a in node.names}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {t.id for t in node.targets if isinstance(t, ast.Name)}
    if isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _shadowing_definitions(source: str, owned: set[str]) -> list[str]:
    """Owned names the source defines itself: an assignment whose value is not a bare name still imported from the SSOT.

    Bindings are tracked in source order, so an imported alias that is rebound locally loses its SSOT provenance.
    """
    found: list[str] = []
    imported: set[str] = set()
    for node in _module_level_statements(ast.parse(source).body):
        bound = _rebound_names(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in owned:
            found.append(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and bound:
            is_alias = isinstance(node.value, ast.Name) and node.value.id in imported
            found.extend(sorted(n for n in bound if n in owned and not is_alias))
        imported -= bound
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(_SSOT_MODULE_PREFIX):
            imported |= bound
    return found


def _exempt_names(path: Path) -> set[str]:
    return {name for name, home in _DERIVED_HOMES.items() if home == path}


def _voice_sources() -> list[Path]:
    files: list[Path] = []
    for root in _VOICE_ROOTS:
        files.extend(sorted(root.rglob("*.py")) if root.is_dir() else [root])
    return [p for p in files if not p.name.endswith("_test.py") and not p.name.startswith("test_")]


def test_no_voice_module_defines_a_constant_the_ssot_owns():
    owned = _owned_names()
    assert owned == _VOICE_NAMES, f"SSOT no longer owns: {sorted(_VOICE_NAMES - owned)}"  # reach floor
    sources = _voice_sources()
    assert len(sources) >= 10, "the scan stopped seeing the voice tree"
    offenders = {
        str(p.relative_to(_ROOT)): hits
        for p in sources
        if (hits := _shadowing_definitions(p.read_text(encoding="utf-8"), owned - _exempt_names(p)))
    }
    assert not offenders, f"voice modules shadow SSOT constants: {offenders}"


def test_contrast_a_placeholder_is_flagged_and_a_reexport_is_not():
    owned = {"HIGH_RISK_INTENTS", "NUMBER_RE", "match_intent_from_patterns", "HIGH_RISK_COMMAND_TYPES"}
    assert _shadowing_definitions("HIGH_RISK_INTENTS = []\nNUMBER_RE = None\n", owned) == [
        "HIGH_RISK_INTENTS",
        "NUMBER_RE",
    ]
    assert _shadowing_definitions("def match_intent_from_patterns(a, b): ...\n", owned) == [
        "match_intent_from_patterns"
    ]
    assert _shadowing_definitions("_HIGH_RISK_INTENTS = HIGH_RISK_INTENTS\nOTHER = []\n", owned) == []
    reexport = "from autobot_shared.ssot_constants import NUMBER_RE as _N\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(reexport, owned) == []


def test_contrast_a_bare_name_that_is_not_an_ssot_import_is_still_a_placeholder():
    owned = {"HIGH_RISK_INTENTS", "HIGH_RISK_COMMAND_TYPES"}
    assert _shadowing_definitions("_EMPTY = frozenset()\nHIGH_RISK_INTENTS = _EMPTY\n", owned) == ["HIGH_RISK_INTENTS"]
    local = "from voice_processing.local import _EMPTY\nHIGH_RISK_INTENTS = _EMPTY\n"
    assert _shadowing_definitions(local, owned) == ["HIGH_RISK_INTENTS"]
    assert _shadowing_definitions("HIGH_RISK_COMMAND_TYPES = frozenset()\n", owned) == ["HIGH_RISK_COMMAND_TYPES"]


def test_contrast_module_level_control_flow_is_scanned_but_function_and_class_bodies_are_not():
    owned = {"HIGH_RISK_INTENTS", "NUMBER_RE"}
    assert _shadowing_definitions("if True:\n    HIGH_RISK_INTENTS = []\n", owned) == ["HIGH_RISK_INTENTS"]
    assert _shadowing_definitions("try:\n    pass\nexcept ImportError:\n    NUMBER_RE = None\n", owned) == ["NUMBER_RE"]
    match_src = "match 1:\n    case 1:\n        NUMBER_RE = None\n"
    assert _shadowing_definitions(match_src, owned) == ["NUMBER_RE"]
    cond_reexport = "from autobot_shared.ssot_constants import NUMBER_RE as _N\nif True:\n    NUMBER_RE = _N\n"
    assert _shadowing_definitions(cond_reexport, owned) == []
    assert _shadowing_definitions("def f():\n    NUMBER_RE = None\nclass C:\n    NUMBER_RE = None\n", owned) == []


def test_contrast_a_bare_annotation_is_not_a_definition_but_an_annotated_value_is():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE\n"
    assert _shadowing_definitions(imp + "NUMBER_RE: object\n", owned) == []
    assert _shadowing_definitions(imp + "NUMBER_RE: object = None\n", owned) == ["NUMBER_RE"]


def test_contrast_a_rebound_alias_loses_its_ssot_provenance():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    assert _shadowing_definitions(imp + "_N = None\nNUMBER_RE = _N\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions(imp + "NUMBER_RE = _N\n", owned) == []
