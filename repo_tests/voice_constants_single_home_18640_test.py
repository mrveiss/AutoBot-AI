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

What it cannot see: a constant defined under a different name, or defined inside a function or class body.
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


def _ssot_imports(tree: ast.Module) -> set[str]:
    """Names the module imports from an SSOT module (``autobot_shared.ssot*``)."""
    return {
        a.asname or a.name
        for n in tree.body
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(_SSOT_MODULE_PREFIX)
        for a in n.names
    }


def _shadowing_definitions(source: str, owned: set[str]) -> list[str]:
    """Owned names the source defines itself: an assignment whose value is not a bare name imported from the SSOT."""
    found: list[str] = []
    tree = ast.parse(source)
    imported = _ssot_imports(tree)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in owned:
            found.append(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            is_alias = isinstance(node.value, ast.Name) and node.value.id in imported
            found.extend(t.id for t in targets if isinstance(t, ast.Name) and t.id in owned and not is_alias)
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
