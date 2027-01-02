# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Dangerous-command patterns have one home: ``security/command_patterns.py`` (#15449).

WHAT COUNTS AS A LIST: one collection literal (list, tuple, set or dict, its nested literals included) that
holds two or more different strings with one of the shapes in :data:`SHAPES`. An f-string is read as its
literal parts. A list outside the home is a second set unless :data:`OTHER_CONCEPTS` names it with its reason.

WHAT THE GUARD DOES NOT SEE, so a clean run is not read as more than it is:

* commands with none of the shapes: a fork bomb, ``shred``, ``fdisk``, ``passwd``, ``eval``, a redirect into
  ``/dev/`` or ``/etc/``, and any command not named in :data:`SHAPES`;
* bare command names (``{"rm", "mkfs", "userdel"}``): a deny list of programs is another concept;
* a list with only one shaped string, even beside others without a shape;
* strings passed as separate arguments of a call, built at run time, or longer than 200 characters;
* Python outside :data:`ROOTS`, anything that is not Python, and tests (``tests/`` folders, ``test_*``,
  ``*_test.py``, ``conftest.py``, ``repo_tests/``).
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path
from typing import Iterator

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._parse_cache import parse
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
HOME = "autobot-backend/security/command_patterns.py"

#: The component and tooling trees that hold Python; the scope the reach declaration claims.
ROOTS = (
    "autobot-backend/",
    "autobot-browser-worker/",
    "autobot-infrastructure/",
    "autobot-npu-worker/",
    "autobot-slm-backend/",
    "autobot-tts-worker/",
    "autobot_shared/",
    "libs/",
    "pipeline-scripts/",
    "plugins/",
    "scripts/",
    "tools/",
)

_JUDGE = "autobot-backend/judges/security_risk_judge.py"
_DETECTOR = "autobot-backend/security/prompt_injection_detector.py"
_STEP_MODELS = "autobot-backend/services/advanced_workflow/models.py"

#: (file, function or assigned name) -> why its list is not a second set of refused commands.
OTHER_CONCEPTS: dict[tuple[str, str], str] = {
    (_JUDGE, "_get_destructive_patterns"): "risk categories an LLM judge scores; advice, not a refusal list",
    (_JUDGE, "_get_privilege_escalation_patterns"): "risk categories the same judge scores",
    (_DETECTOR, "_PROMPT_ONLY_PATTERNS"): (
        "scores prompt text that may quote a command; derives the shared part from the home (#15459)"
    ),
    (_DETECTOR, "test_cases"): "sample inputs of the module's own demo, run only as a script",
    ("autobot-backend/security/secure_llm_command_parser.py", "test_responses"): (
        "sample model replies of the module's own demo, run only as a script"
    ),
    ("autobot-backend/security/injection_patterns.py", "INJECTION_PATTERNS"): (
        "screens text, commands in the parser included, for signs of prompt injection; some signs are command shapes"
    ),
    ("autobot-backend/security/read_mode_checks.py", "READ_CRITICAL_PATTERNS"): (
        "attacks looked for in content an agent reads: forged markers, scripts, substitutions"
    ),
    ("autobot-backend/code_intelligence/shell_analyzer.py", "SECURITY_PATTERNS_CRITICAL"): (
        "findings about shell scripts under analysis"
    ),
    ("autobot-backend/security/enterprise/threat_detection/engine.py", "_load_injection_patterns"): (
        "detection signatures read against audit events"
    ),
    ("autobot_shared/ssot_constants.py", "RISKY_COMMAND_PATTERNS"): (
        "terminal routes match it as plain substrings to grade a typed command and refuse it on the admin route; "
        "the canonical patterns would refuse a different set there"
    ),
    (_STEP_MODELS, "CRITICAL_RISK_PATTERNS"): "risk level shown for a workflow step",
    (_STEP_MODELS, "HIGH_RISK_PATTERNS"): "risk level shown for a workflow step",
}

_COLLECTIONS = (ast.List, ast.Tuple, ast.Set, ast.Dict)
_MAX_PATTERN_LENGTH = 200  # longer strings are prose, not patterns
#: Shape name -> what it looks like once :func:`_as_text` has turned regex spacing into plain spaces.
SHAPES: dict[str, re.Pattern] = {
    name: re.compile(source)
    for name, source in (
        ("recursive-or-path-rm", r"(?<![\w-])rm +(?:\(?-|\(\?:-|\.\*)"),
        ("dd", r"(?<![\w-])dd +(?:if=|of=|\.\*|$)"),
        ("chmod-777", r"(?<![\w-])chmod[ .*]*(?:-R +)?(?:\[47\]|7)77"),
        ("sudo-destructive", r"(?<![\w-])sudo +(?:\(\?:|\()?(?:rm|su|dd|mkfs|chmod|chown)\b"),
        ("download-piped-to-shell", r"(?:curl|wget)\b.*\| *(?:sudo +)?(?:ba|z|da)?sh\b"),
        ("download-substitution", r"\$\(.{0,60}(?:curl|wget)\b"),
        ("flush-firewall", r"(?<![\w-])iptables +-F\b"),
        ("delete-account", r"(?<![\w-])(?:userdel|groupdel)(?=[ .\\])"),
        ("shadow-file", r"/etc/shadow"),
        ("kill-9", r"(?<![\w-])kill +-9\b"),
    )
}
_NON_PRODUCT = re.compile(r"(^repo_tests/|(^|/)tests/|(^|/)test_[^/]*$|_test\.py$|(^|/)conftest\.py$)")


def _as_text(literal: str) -> str:
    """*literal* with regex spacing as plain spaces and escaped punctuation unescaped."""
    text = re.sub(r"\[ \\t\](?:\{[^}]*\}|[+*?])?", " ", literal)
    text = re.sub(r"\\s(?:\{[^}]*\}|[+*?])?", " ", text).replace(r"\b", "")
    return re.sub(r"\\([-|$()/.])", r"\1", text)


def shape_of(literal: str) -> str | None:
    """The shape that makes *literal* read as a destructive-command pattern; None = none."""
    if len(literal) > _MAX_PATTERN_LENGTH:
        return None
    text = _as_text(literal)
    if found := next((name for name, shape in SHAPES.items() if shape.search(text)), None):
        return found
    if "mkfs" in literal and "\\" in literal:  # the bare word is a program name
        return "mkfs"
    spaced = any(token in literal for token in ("\\b", "\\s", "[ \\t]"))
    return "power-off" if spaced and ("shutdown" in literal or "reboot" in literal) else None


def _strings(node: ast.AST) -> Iterator[str]:
    """Every string literal below *node*; an f-string as its literal parts joined."""
    if isinstance(node, ast.JoinedStr):
        yield "".join(part.value for part in node.values if isinstance(part, ast.Constant))
        return
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    for child in ast.iter_child_nodes(node):
        yield from _strings(child)


def _assigned_name(node: ast.AST) -> str | None:
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    return next((target.id for target in targets if isinstance(target, ast.Name)), None)


def lists_in(source: str) -> set[str]:
    """Owners (enclosing function, else assigned name) of every dangerous-pattern list in *source*."""
    found: set[str] = set()

    def visit(node: ast.AST, owner: str, in_function: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner, in_function = node.name, True
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and not in_function:
            owner = _assigned_name(node) or owner
        if isinstance(node, _COLLECTIONS) and len({text for text in _strings(node) if shape_of(text)}) >= 2:
            found.add(owner)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, owner, in_function)

    visit(parse(source), "<module>", False)
    return found


def _in_scope(rel: str) -> bool:
    return rel.startswith(ROOTS) and not _NON_PRODUCT.search(rel)


def _product_files(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []  # an empty tree: the reach declaration below raises the typed refusal instead
    return [rel for rel in tracked if _in_scope(rel)]


def _product_file_count(root: Path) -> int:
    """The same population without the git glob: every tracked file, filtered by suffix in Python."""
    try:
        return sum(1 for rel in tracked_paths(root) if rel.endswith(".py") and _in_scope(rel))
    except EmptyEnumeration:
        return 0


#: Every product .py file under ROOTS, so the fraction is 1.0 and no floor needs re-pinning as the tree grows.
REACH = declare(
    "one-dangerous-command-set-sweep",
    discover=_product_files,
    reference=_product_file_count,
    min_fraction=1.0,
    roots=ROOTS,
    what="product Python files swept for a second dangerous-command pattern list",
)


@functools.lru_cache(maxsize=1)
def _tree_lists() -> frozenset[tuple[str, str]]:
    files = REACH.examined(_ROOT)
    found: set[tuple[str, str]] = set()
    for rel in files:
        path = _ROOT / rel
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            found.update((rel, owner) for owner in lists_in(source))
        except SyntaxError:
            continue  # the lint gates own unparsable files
    REACH.completed(files, _ROOT)
    return frozenset(found)


def test_no_second_dangerous_command_list() -> None:
    second = sorted(key for key in _tree_lists() if key[0] != HOME and key not in OTHER_CONCEPTS)

    assert not second, f"#15449: a second dangerous-command list {second}; add the patterns to {HOME}"


def test_every_other_concept_entry_still_names_a_list() -> None:
    assert not sorted(set(OTHER_CONCEPTS) - _tree_lists()), "#15449: remove the entries whose list is gone"


def test_the_home_itself_is_seen() -> None:
    """A known positive: a sweep that cannot see the home would report a clean tree for the wrong reason."""
    assert {"DANGEROUS_REGEX_PATTERNS", "_COMPOSED_LINE_PATTERNS", "_GENERATED_COMMAND_PATTERNS"} <= {
        owner for rel, owner in _tree_lists() if rel == HOME
    }


#: One planted list per shape: two different strings of that shape and no other.
_PLANTED = {
    "recursive-or-path-rm": (r"rm\s+-r", r"rm\s.*/"),
    "dd": (r"dd\s+.*of=/dev/", "dd if="),
    "chmod-777": (r"chmod\s+777", r"\bchmod\s+[47]77"),
    "sudo-destructive": (r"sudo\s+(rm|dd|mkfs)", r"sudo\s+su\s*-"),
    "download-piped-to-shell": (r"curl.*\|\s*bash", r"wget.*\|\s*sh"),
    "download-substitution": (r"\$\([ \t]{0,8}curl", r"\$\(wget "),
    "flush-firewall": (r"iptables\s+-F", "iptables -F INPUT"),
    "delete-account": (r"userdel\s+", r"groupdel\s+"),
    "shadow-file": (r"/etc/shadow", "cat /etc/shadow"),
    "kill-9": (r"\bkill\s+-9\s+-1\b", "kill -9 1"),
    "mkfs": (r"\bmkfs\b", r"mkfs\."),
    "power-off": (r"\bshutdown\b", r"[;&|][ \t]{0,8}reboot"),
}


def test_every_shape_has_a_planted_list() -> None:
    assert set(_PLANTED) == {*SHAPES, "mkfs", "power-off"}


@pytest.mark.parametrize("shape", _PLANTED)
def test_a_planted_list_of_each_shape_is_caught(shape: str) -> None:
    assert [shape_of(literal) for literal in _PLANTED[shape]] == [shape, shape]
    assert lists_in(f"BAD = {list(_PLANTED[shape])!r}\n") == {"BAD"}


@pytest.mark.parametrize(
    "source",
    [
        'BAD = tuple(re.compile(p) for p in (r"dd\\s+.*of=/dev/", r"\\bmkfs\\b"))\n',
        'def patterns():\n    return {"a": r"rm\\s.*/", "b": r"\\bshutdown\\b|\\breboot\\b"}\n',
        'BAD = (rf"\\$\\([ \\t]{{0,8}}(?:curl|{SH})", rf"{PRE}rm\\s+-r")\n',
    ],
    ids=["generator", "dict-in-function", "f-strings"],
)
def test_other_ways_of_writing_a_list_are_caught(source: str) -> None:
    assert lists_in(source)


@pytest.mark.parametrize(
    "source",
    [
        'NAMES = {"rm", "mkfs", "sudo", "shutdown", "userdel"}\n',
        'ONE = [r"rm\\s+-r", "ls"]\n',
        'STEPS = ["restart the service", "reboot the node after updates"]\n',
    ],
)
def test_names_single_patterns_and_prose_are_not_lists(source: str) -> None:
    assert not lists_in(source)
