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
see module-level control flow (if/match/try/with/for/while) and tracks an alias's SSOT provenance path-sensitively:
a branch join keeps only the aliases imported on every path, and a rebinding ends the provenance.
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


def _simple_stmt(node: ast.stmt, imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """Check one non-compound statement and return the aliases still imported from the SSOT after it."""
    bound = _rebound_names(node)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in owned:
        found.append(node.name)
    elif isinstance(node, (ast.Assign, ast.AnnAssign)) and bound:
        is_alias = isinstance(node.value, ast.Name) and node.value.id in imported
        found.extend(sorted(n for n in bound if n in owned and not is_alias))
    out = imported - bound
    if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(_SSOT_MODULE_PREFIX):
        out |= bound
    return out


_EXITS = (ast.Raise, ast.Return, ast.Continue, ast.Break)


def _falls_through(body: list[ast.stmt]) -> bool:
    """False when the block ends in raise/return/continue/break, so its state never reaches the join."""
    return not (body and isinstance(body[-1], _EXITS))


def _join(paths: list[tuple[list[ast.stmt], set[str]]], fallback: set[str]) -> set[str]:
    """Intersect the outgoing sets of the paths that fall through; *fallback* when none does."""
    reaching = [state for block, state in paths if _falls_through(block)]
    return set.intersection(*reaching) if reaching else fallback


def _walk_if(node: ast.If, imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """Both branches start from the incoming set; the join keeps what holds on every path that falls through."""
    taken = _walk(node.body, set(imported), owned, found)
    skipped = _walk(node.orelse, set(imported), owned, found)
    return _join([(node.body, taken), (node.orelse, skipped)], taken & skipped)


def _walk_match(node: ast.Match, imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """No case may match, so the incoming set joins the intersection too (a wildcard is treated the same)."""
    paths = [(case.body, _walk(case.body, set(imported), owned, found)) for case in node.cases]
    return _join([([], set(imported)), *paths], set(imported))


def _walk_loop(
    node: ast.For | ast.AsyncFor | ast.While, imported: set[str], owned: set[str], found: list[str]
) -> set[str]:
    """The body may run zero times: join incoming with after-body, then run orelse from that."""
    after_body = _walk(node.body, set(imported), owned, found)
    return _walk(node.orelse, imported & after_body, owned, found)


def _walk_try(node: ast.Try, imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """Handlers start from incoming ∩ after-body; orelse continues from after-body.

    ``finalbody`` also runs when the body raises part-way, so it is checked from the state every path shares
    (incoming included); the state after the statement is the normal-path join, which skips handlers that re-raise.
    """
    after_body = _walk(node.body, set(imported), owned, found)
    handler_start = imported & after_body
    handlers = [(h.body, _walk(h.body, set(handler_start), owned, found)) for h in node.handlers]
    after_else = _walk(node.orelse, set(after_body), owned, found)
    normal = _join([(node.orelse or node.body, after_else), *handlers], after_else)
    _walk(node.finalbody, handler_start.intersection(after_else, *(state for _, state in handlers)), owned, found)
    return _walk(node.finalbody, normal, owned, [])


def _walk_stmt(node: ast.stmt, imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """Dispatch one statement; def and class bodies are never entered."""
    if isinstance(node, ast.If):
        return _walk_if(node, imported, owned, found)
    if isinstance(node, ast.Match):
        return _walk_match(node, imported, owned, found)
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        return _walk_loop(node, imported, owned, found)
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return _walk(node.body, imported, owned, found)
    if isinstance(node, _TRY_NODES):
        return _walk_try(node, imported, owned, found)
    return _simple_stmt(node, imported, owned, found)


def _walk(body: list[ast.stmt], imported: set[str], owned: set[str], found: list[str]) -> set[str]:
    """Walk statements in order, appending shadowing definitions to *found*; return the outgoing ``imported`` set."""
    for node in body:
        imported = _walk_stmt(node, imported, owned, found)
    return imported


def _shadowing_definitions(source: str, owned: set[str]) -> list[str]:
    """Owned names the source defines itself: an assignment whose value is not a bare name still imported from the SSOT.

    Alias provenance is path-sensitive (see ``_walk``): an alias imported on only one branch, or rebound locally,
    loses its SSOT provenance at the join.
    """
    found: list[str] = []
    _walk(ast.parse(source).body, set(), owned, found)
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


def test_contrast_an_ssot_import_on_only_one_branch_does_not_vouch_for_the_alias():
    owned = {"NUMBER_RE"}
    one_branch = (
        "if True:\n    _N = None\nelse:\n    from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
        "NUMBER_RE = _N\n"
    )
    assert _shadowing_definitions(one_branch, owned) == ["NUMBER_RE"]
    both = (
        "if True:\n    from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
        "else:\n    from autobot_shared.ssot_constants import NUMBER_RE as _N\nNUMBER_RE = _N\n"
    )
    assert _shadowing_definitions(both, owned) == []


def test_contrast_loops_and_try_paths_keep_provenance_only_where_every_path_imports():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    loop = "for _ in []:\n    " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(loop, owned) == ["NUMBER_RE"]  # zero iterations: _N is never imported
    swallowed = "try:\n    " + imp + "except ImportError:\n    _N = None\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(swallowed, owned) == ["NUMBER_RE"]
    reraised = "try:\n    " + imp + "except ImportError:\n    raise\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(reraised, owned) == []  # the handler never reaches the join
    finally_src = "try:\n    " + imp + "finally:\n    NUMBER_RE = _N\n"
    assert _shadowing_definitions(finally_src, owned) == ["NUMBER_RE"]  # finally also runs when the import raised
    after_finally = "try:\n    " + imp + "finally:\n    pass\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(after_finally, owned) == []  # only the normal path continues past the try
    branch_exit = "if False:\n    raise SystemExit\nelse:\n    " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(branch_exit, owned) == []
