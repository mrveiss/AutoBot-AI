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
a branch join keeps only the aliases imported on every path that reaches it, a rebinding ends the provenance,
loops are followed until their state is stable, ``break`` skips the loop's ``else``, and a handler starts from the
state before any statement of its ``try`` body. Every store or delete of a plain name ends provenance (tuple and
starred targets, ``+=``, ``del``, walrus, ``with ... as``); a comprehension's own targets are its own scope, but its
walrus binds outside, as does one in a lambda/def default, decorator, annotation or class base. A match capture
binds even when its guard fails. It over-approximates (a ``while True`` is assumed to be able to exhaust), so it
can flag odd but valid code. Not followed: a walrus inside a compound statement's test, and
a ``finally`` that runs on a ``break``/``continue``/``return`` leaving its ``try``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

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
        owned |= _module_names(parse_cache.parse(path.read_text(encoding="utf-8")))
    return (owned | set(_DERIVED_HOMES)) & _VOICE_NAMES


_TRY_NODES = tuple(n for n in (ast.Try, getattr(ast, "TryStar", None)) if n is not None)


_NESTED_SCOPES = (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _enclosing_parts(scope: ast.AST) -> list[ast.AST]:
    """The parts of a lambda, def or class the ENCLOSING scope evaluates: decorators, defaults, annotations, bases.

    PEP 695 ``type_params`` are left out: their bounds and defaults run in an annotation scope, where a walrus is a
    SyntaxError, so they cannot bind here.
    """
    parts: list[ast.AST] = list(getattr(scope, "decorator_list", []))
    if isinstance(scope, ast.ClassDef):
        return parts + scope.bases + [k.value for k in scope.keywords]
    args = scope.args
    parts += args.defaults + [d for d in args.kw_defaults if d is not None]
    if not isinstance(scope, ast.Lambda):
        every = args.posonlyargs + args.args + args.kwonlyargs + [a for a in (args.vararg, args.kwarg) if a]
        parts += [a.annotation for a in every if a.annotation] + ([scope.returns] if scope.returns else [])
    return parts


def _children(node: ast.AST) -> list[ast.AST]:
    """A node's children in ITS scope: a nested scope contributes only its enclosing-scope parts."""
    if isinstance(node, _NESTED_SCOPES):
        return _enclosing_parts(node)
    return list(ast.iter_child_nodes(node))


def _walrus_names(tree: ast.AST) -> set[str]:
    """Names bound by ``:=`` in *tree*'s scope (PEP 572): a comprehension walrus leaks out, and so does one in a
    lambda/def default, decorator, annotation or class base, which the enclosing scope evaluates."""
    names: set[str] = set()
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        stack.extend(_children(node))
    return names


def _stored_names(tree: ast.AST) -> set[str]:
    """Plain names *tree* stores to or deletes in ITS scope: tuple/starred targets, ``+=``, ``del``, walrus, ``with``.

    Lambda, def, class and comprehension bodies are separate scopes, so their targets are not bindings here;
    only a walrus leaks out of them, from a comprehension or from a nested scope's enclosing parts.
    """
    names: set[str] = set()
    stack = [tree]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _COMPREHENSIONS + _NESTED_SCOPES):
                names |= _walrus_names(child)
            else:
                stack.append(child)
    return names


def _rebound_names(node: ast.stmt) -> set[str]:
    """Names a simple statement binds or deletes, which ends any SSOT provenance they held."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return {(a.asname or a.name).split(".")[0] for a in node.names}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name} | _walrus_names(node)
    if isinstance(node, ast.AnnAssign) and node.value is None:
        return set()  # a bare annotation binds nothing
    return _stored_names(node)


def _is_reexport(node: ast.Assign | ast.AnnAssign, state: set[str]) -> bool:
    """Plain-name targets bound to a bare alias still imported from the SSOT; an unpack (``A, b = _N``) is not."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    plain = all(isinstance(t, ast.Name) for t in targets)
    return plain and isinstance(node.value, ast.Name) and node.value.id in state


def _meet(states: "list[set[str] | None]") -> "set[str] | None":
    """Aliases still SSOT-imported on every path that reaches the join; None when no path reaches it."""
    live = [state for state in states if state is not None]
    return set.intersection(*live) if live else None


def _irrefutable(pattern: ast.pattern) -> bool:
    """A bare capture or wildcard (``case _`` / ``case x``), or an or-pattern holding one, always matches."""
    if isinstance(pattern, ast.MatchOr):
        return any(_irrefutable(p) for p in pattern.patterns)
    return isinstance(pattern, ast.MatchAs) and pattern.pattern is None


def _pattern_names(pattern: ast.pattern) -> set[str]:
    """Names a match pattern binds, which end any SSOT provenance they held."""
    names = {getattr(n, "name", None) for n in ast.walk(pattern) if isinstance(n, (ast.MatchAs, ast.MatchStar))}
    names |= {n.rest for n in ast.walk(pattern) if isinstance(n, ast.MatchMapping)}
    return {name for name in names if name}


class _Flow:
    """Module-level alias provenance: a state is the set of names still bound to an SSOT import, or None where
    control cannot reach (after raise/return/break/continue). Every statement in a try body is a possible raise
    point, loops iterate until their head state is stable, and ``break`` exits skip the loop's ``else``."""

    def __init__(self, owned: set[str]) -> None:
        self.owned = owned
        self.found: dict[tuple[int, str], str] = {}
        self.raise_frames: list[list[set[str]]] = []
        self.loop_frames: list[tuple[list[set[str]], list[set[str]]]] = []

    def walk(self, body: list[ast.stmt], state: "set[str] | None") -> "set[str] | None":
        for node in body:
            if state is None:
                return None
            for frame in self.raise_frames:
                frame.append(set(state))
            state = self.stmt(node, state)
        return state

    def stmt(self, node: ast.stmt, state: set[str]) -> "set[str] | None":
        """Dispatch one statement; def and class bodies are never entered."""
        if isinstance(node, ast.If):
            return _meet([self.walk(node.body, set(state)), self.walk(node.orelse, set(state))])
        if isinstance(node, ast.Match):
            return self.match(node, state)
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            return self.loop(node, state)
        if isinstance(node, (ast.With, ast.AsyncWith)):
            bound = set().union(*(_stored_names(item.optional_vars) for item in node.items if item.optional_vars))
            return self.walk(node.body, state - bound)
        if isinstance(node, _TRY_NODES):
            return self.try_(node, state)
        return self.simple(node, state)

    def jump(self, node: ast.stmt, state: set[str]) -> None:
        """raise/return/break/continue: record a loop exit or re-entry, and make what follows unreachable."""
        if isinstance(node, (ast.Break, ast.Continue)) and self.loop_frames:
            breaks, continues = self.loop_frames[-1]
            (breaks if isinstance(node, ast.Break) else continues).append(set(state))

    def simple(self, node: ast.stmt, state: set[str]) -> "set[str] | None":
        """Check one non-compound statement and return the aliases still imported from the SSOT after it."""
        if isinstance(node, (ast.Raise, ast.Return, ast.Break, ast.Continue)):
            self.jump(node, state)
            return None
        bound = _rebound_names(node)
        flagged: set[str] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            flagged = {node.name} & self.owned
        elif isinstance(node, ast.AugAssign) or (
            isinstance(node, (ast.Assign, ast.AnnAssign)) and not _is_reexport(node, state)
        ):
            flagged = bound & self.owned
        flagged |= _walrus_names(node) & self.owned  # for a def or class: only its enclosing-scope parts
        for name in sorted(flagged):
            self.found.setdefault((node.lineno, name), name)
        out = state - bound
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(_SSOT_MODULE_PREFIX):
            out |= bound
        return out

    def match(self, node: ast.Match, state: set[str]) -> "set[str] | None":
        """A capture binds even when the guard (or a later sub-pattern) fails, so every path drops the captures.

        ``fail`` is the state flowing to the next case and to the no-match exit; an unguarded irrefutable case ends it.
        """
        exits: list["set[str] | None"] = []
        fail: "set[str] | None" = set(state)
        for case in node.cases:
            if fail is None:
                break
            matched = fail - _pattern_names(case.pattern)
            exits.append(self.walk(case.body, set(matched)))
            fail = None if case.guard is None and _irrefutable(case.pattern) else matched
        return _meet([*exits, fail])

    def loop(self, node: ast.For | ast.AsyncFor | ast.While, state: set[str]) -> "set[str] | None":
        """Iterate the body until the head state is stable; ``else`` runs on exhaustion, never after a break."""
        is_for = isinstance(node, (ast.For, ast.AsyncFor))
        targets = {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)} if is_for else set()
        head = set(state)
        while True:
            breaks: list[set[str]] = []
            continues: list[set[str]] = []
            self.loop_frames.append((breaks, continues))
            end = self.walk(node.body, head - targets)
            self.loop_frames.pop()
            settled = _meet([head, end, *continues])
            if settled == head:
                break
            head = settled
        return _meet([self.walk(node.orelse, set(head)), *breaks])

    def try_(self, node: ast.Try, state: set[str]) -> "set[str] | None":
        """Handlers start from the state before ANY body statement; ``finally`` from every path's state."""
        raised: list[set[str]] = []
        self.raise_frames.append(raised)
        after_body = self.walk(node.body, set(state))
        self.raise_frames.pop()
        handler_start = _meet(raised) or set()
        escaped: list[set[str]] = []
        self.raise_frames.append(escaped)
        handlers = [self.walk(h.body, handler_start - {h.name or ""}) for h in node.handlers]
        normal = _meet([self.walk(node.orelse, after_body), *handlers])
        self.raise_frames.pop()
        if not node.finalbody:
            return normal
        self.walk(node.finalbody, _meet([normal, handler_start, *escaped]))
        return self.walk(node.finalbody, normal)


def _shadowing_definitions(source: str, owned: set[str]) -> list[str]:
    """Owned names the source defines itself: an assignment whose value is not a bare name still imported from the SSOT.

    Alias provenance is path-sensitive (see ``_Flow``): an alias imported on only one path, rebound locally, lost
    on a later loop iteration, or lost before a statement that raised, loses its SSOT provenance at the join.
    """
    flow = _Flow(owned)
    flow.walk(parse_cache.parse(source).body, set())
    return list(flow.found.values())


def _exempt_names(path: Path) -> set[str]:
    return {name for name, home in _DERIVED_HOMES.items() if home == path}


def _voice_sources() -> list[Path]:
    files: list[Path] = []
    for root in _VOICE_ROOTS:
        files.extend(sorted(root.rglob("*.py")) if root.is_dir() else [root])
    return [p for p in files if not is_test_filename(p.name)]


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


def test_contrast_exhaustive_match_loop_carried_state_break_and_mid_try_raises():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    exhaustive = "match 1:\n    case _:\n        " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(exhaustive, owned) == []  # the wildcard always matches: no no-match path
    guarded = "match 1:\n    case _ if False:\n        " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(guarded, owned) == ["NUMBER_RE"]
    carried = imp + "for _ in range(2):\n    NUMBER_RE = _N\n    _N = None\n"
    assert _shadowing_definitions(carried, owned) == ["NUMBER_RE"]  # the second iteration assigns None
    kept = imp + "for _ in range(2):\n    NUMBER_RE = _N\n"
    assert _shadowing_definitions(kept, owned) == []
    broken = imp + "for _ in [1]:\n    _N = None\n    break\nelse:\n    " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(broken, owned) == ["NUMBER_RE"]  # break skips the re-import in else
    exhausted = imp + "for _ in [1]:\n    _N = None\nelse:\n    " + imp + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(exhausted, owned) == []
    mid_try = imp + "try:\n    _N = None\n    int('bad')\n    " + imp + "except ValueError:\n    pass\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(mid_try, owned) == ["NUMBER_RE"]  # int() raises before the re-import
    restored = imp + "try:\n    " + imp + "except ImportError:\n    raise\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(restored, owned) == []


def test_contrast_every_rebinding_form_ends_provenance_and_an_augmented_owned_name_is_flagged():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    for rebind in (
        "del _N\n",
        "_N += 1\n",
        "_N, _x = None, None\n",
        "(_N := None)\n",
        "with open('f') as _N:\n    pass\n",
    ):
        assert _shadowing_definitions(imp + rebind + "NUMBER_RE = _N\n", owned) == ["NUMBER_RE"], rebind
    assert _shadowing_definitions(imp + "NUMBER_RE = _N\nNUMBER_RE += 1\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions("NUMBER_RE, _x = None, None\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions(imp + "NUMBER_RE, _x = _N\n", owned) == ["NUMBER_RE"]  # an unpack, not a re-export


def test_contrast_comprehension_targets_are_not_module_bindings_but_a_comprehension_walrus_is():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    local = imp + "values = [_N for _N in range(2)]\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(local, owned) == []
    assert _shadowing_definitions(imp + "_N = None\nvalues = [_N for _N in range(2)]\nNUMBER_RE = _N\n", owned) == [
        "NUMBER_RE"
    ]
    assert _shadowing_definitions(imp + "[(_N := 0) for x in y]\nNUMBER_RE = _N\n", owned) == ["NUMBER_RE"]


def test_contrast_a_module_scope_walrus_on_an_owned_name_is_a_definition():
    owned = {"NUMBER_RE"}
    assert _shadowing_definitions("(NUMBER_RE := None)\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions("(OTHER := None)\n", owned) == []
    assert _shadowing_definitions("[(NUMBER_RE := 0) for x in y]\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions("f = lambda: (NUMBER_RE := 0)\n", owned) == []


def test_contrast_a_match_capture_binds_even_when_the_guard_fails():
    owned = {"NUMBER_RE"}
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    body = "        " + imp
    guarded = imp + "match 1:\n    case _N if False:\n" + body + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(guarded, owned) == ["NUMBER_RE"]
    unguarded = imp + "match 1:\n    case _N:\n" + body + "NUMBER_RE = _N\n"
    assert _shadowing_definitions(unguarded, owned) == []  # irrefutable and unguarded: the body always runs
    later = imp + "match 1:\n    case _N if False:\n        pass\n    case 2:\n        pass\nNUMBER_RE = _N\n"
    assert _shadowing_definitions(later, owned) == ["NUMBER_RE"]


def test_contrast_a_walrus_in_a_nested_scopes_enclosing_parts_binds_in_the_module():
    owned = {"NUMBER_RE"}
    leaks = (
        "f = lambda a=(NUMBER_RE := 0): a\n",
        "def f(a=(NUMBER_RE := 0)): ...\n",
        "@d(NUMBER_RE := 0)\ndef f(): ...\n",
        "def f(a: (NUMBER_RE := int)): ...\n",
        "def f() -> (NUMBER_RE := int): ...\n",
        "class C(NUMBER_RE := object): ...\n",
        "class C(metaclass=(NUMBER_RE := type)): ...\n",
    )
    for source in leaks:
        assert _shadowing_definitions(source, owned) == ["NUMBER_RE"], source
    assert _shadowing_definitions("def f():\n    (NUMBER_RE := 0)\n", owned) == []  # the body is its own scope
    imp = "from autobot_shared.ssot_constants import NUMBER_RE as _N\n"
    assert _shadowing_definitions(imp + "def f(a=(_N := 0)): ...\nNUMBER_RE = _N\n", owned) == ["NUMBER_RE"]
    assert _shadowing_definitions(imp + "def f(a=0):\n    _N = 0\nNUMBER_RE = _N\n", owned) == []
