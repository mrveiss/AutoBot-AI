# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restated literal has one home (M4 class 1: #22577, #18056, #16121).

One value spelled in several places drifts: a message that equals a constant in one producer and a retyped
string in another cannot be compared by equality, and a duration or an extension list restated beside the code
that enforces it goes stale silently. Each row below names a literal, the one module that owns it, and the
population that must not retype it. Later literals of the class add a row; nothing here is an exemption list.

**What this detects:** a non-docstring string literal matching the row's pattern in a tracked, non-test Python
file under the row's scope, other than the home file itself. An f-string part counts.

**What it does not detect:** the same value spelled in words, joined by `+` or another operator, or held
in a non-Python file. Those are out of reach of a syntactic check, and nothing here claims them.
"""

from __future__ import annotations

import ast
import functools
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = repo_root()
_ROOTS = ("autobot-backend", "autobot-slm-backend", "autobot_shared", "autobot-infrastructure")
#: Pytest test trees and modules stay out (their literals are fixtures); `test_*.py` scripts are scanned.
_TEST_FILE = re.compile(r"(^|/)(tests?/|[^/]*_test\.py$|conftest\.py$)")
#: A `test_*.py` that imports pytest is a test module (its literals are fixtures); one that does not is a script.
_PYTEST_IMPORT = re.compile(r"(?m)^\s*(import pytest\b|from pytest\b)")


def _is_pytest_module(root: Path, rel: str) -> bool:
    if not re.search(r"(^|/)test_[^/]*\.py$", rel):
        return False
    return bool(_PYTEST_IMPORT.search((root / rel).read_text(encoding="utf-8", errors="replace")))


def _source_files(root: Path) -> list[str]:
    try:
        paths = tracked_paths(root, *_ROOTS)
    except EmptyEnumeration:
        return []
    return [p for p in paths if p.endswith(".py") and not _TEST_FILE.search(p) and not _is_pytest_module(root, p)]


def _all_python(root: Path) -> int:
    try:
        return sum(1 for p in tracked_paths(root, *_ROOTS) if p.endswith(".py"))
    except EmptyEnumeration:
        return 0


#: Measured 2026-11-03: non-test source is about 54% of tracked .py under these roots.
REACH = declare(
    "restated-literal-one-home",
    discover=_source_files,
    reference=_all_python,
    min_fraction=0.4,
    what="non-test python source",
    roots=_ROOTS,
)


@dataclass(frozen=True)
class Row:
    """One literal: who owns it, which files must not retype it, and what a retyping looks like."""

    name: str
    issue: int
    pattern: re.Pattern
    home: str
    scope: tuple[str, ...]


ROWS = (
    Row(
        name="FACT_NOT_FOUND",
        issue=22577,
        pattern=re.compile(r"\bFact not found\b"),
        home="autobot-backend/knowledge/fact_delete.py",
        scope=("autobot-backend/",),
    ),
    Row(
        name="prompt-file extensions",
        issue=16121,
        pattern=re.compile(r"^\.(md|txt|prompt|yml|yaml)$"),
        home="autobot_shared/prompt_files.py",
        scope=("autobot-backend/api/prompts.py", "autobot-backend/prompt_manager.py"),
    ),
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def string_literals(source: str) -> list[str]:
    """Every non-docstring string literal (f-string parts included) in *source*."""
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return []
    skip = _docstring_nodes(tree)
    nodes = (n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return [n.value for n in nodes if id(n) not in skip]


def restaters(row: Row, root: Path, rels) -> list[str]:
    """Files under the row's scope, other than its home, that spell the literal."""
    found = []
    for rel in rels:
        if rel == row.home or not rel.startswith(row.scope):
            continue
        # No raw-text prefilter: it skipped literals split across lines, and an anchored pattern never hit (#20854).
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if any(row.pattern.search(s) for s in string_literals(text)):
            found.append(rel)
    return found


def _examined() -> list[str]:
    examined = REACH.examined(_ROOT)
    REACH.completed(len(examined), _ROOT)
    return examined


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r.name}-{r.issue}")
def test_the_literal_has_one_home(row):
    rels = _examined()
    assert row.home in rels, f"{row.name}: home {row.home} is not in the scanned population; the row is blind"
    spelled = restaters(row, _ROOT, rels)
    assert (
        not spelled
    ), f"{row.name} (#{row.issue}) is retyped in {spelled}. Import it from {row.home} and compare by equality."


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r.name}-{r.issue}")
def test_the_home_still_spells_the_literal(row):
    """Control: the home holds the literal, so a clean sweep above is not an empty pattern."""
    text = (_ROOT / row.home).read_text(encoding="utf-8")
    assert any(row.pattern.search(s) for s in string_literals(text)), f"{row.home} no longer spells {row.name}"


def test_the_detector_reads_literals_not_prose(tmp_path):
    row = ROWS[0]
    (tmp_path / "autobot-backend").mkdir()
    (tmp_path / "autobot-backend/a.py").write_text('x = {"message": "Fact not found"}\n', encoding="utf-8")
    (tmp_path / "autobot-backend/b.py").write_text('y = f"Fact not found: {i}"\n', encoding="utf-8")
    (tmp_path / "autobot-backend/c.py").write_text('"""Says Fact not found."""\nz = FACT_NOT_FOUND\n', encoding="utf-8")
    rels = ["autobot-backend/a.py", "autobot-backend/b.py", "autobot-backend/c.py"]
    assert restaters(row, tmp_path, rels) == ["autobot-backend/a.py", "autobot-backend/b.py"]


@pytest.mark.parametrize(
    "row,source",
    [(ROWS[0], 'x = ("Fact not "\n     "found")\n'), (ROWS[1], 'SUFFIXES = (".md",)\n')],
    ids=["split-literal", "anchored-pattern"],
)
def test_a_retyped_literal_the_raw_text_does_not_match_is_reported(tmp_path, row, source):
    """#20854: the pattern matches the literal, not the file's text; the file is read all the same."""
    rel = row.scope[0] if row.scope[0].endswith(".py") else f"{row.scope[0]}split.py"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text(source, encoding="utf-8")
    assert not row.pattern.search(source), "the case no longer tells the literal from the raw text"
    assert restaters(row, tmp_path, [rel]) == [rel]


# ---------------------------------------------------------------------------
# #18056 -- a timeout message states the duration the code waits on, not a literal.
#
# A timeout enforced from one value and reported from a literal drifts silently. Two had already drifted when this
# guard first landed (environment analysis waited 240 s and reported 120 s; the pip timeout is env-configurable but
# was reported as a fixed 300 s). The pattern below is "timed out after <digits>" in a literal; a message built from
# the constant carries no digits in the literal and passes. A message spelling the number in words, or reported far
# from the call that waits, is out of reach of a syntactic check and nothing here claims it. The population is derived
# twice, from the syntax tree and from the raw text, and compared as a set (RATCHET_BASELINES.md). Every examined
# file is parsed, so a message split across adjacent literals is read as the one string it is (#20854).
# ---------------------------------------------------------------------------

#: "timed out after 30s", "Timeout after 120 seconds", "Analysis timeout (5 minutes)",
#: "Redis set timeout after 2s", "after 10s timeout". Case-insensitive.
_LITERAL = re.compile(r"(?i)\btime(d\s*)?\s*out\s*(after|\()\s*\d|\bafter\s+\d+\s*(s|sec|seconds?)\s+timeout")

#: Closing quote, blank space, opening quote: the join between adjacent literals, removed for the text derivation.
_SEAM = re.compile(r"""["']\s*[rRuUfF]{0,2}["']""")

#: Literals checked against their code and found not to report a wait: the matching line of each, and why.
#: Keyed by the line, not a count, so a removed literal and a new one in the same file are told apart.
_NOT_A_WAIT = {
    "autobot-backend/benchmarks/benchmark_belief_state.py": (
        (
            "1042:ERROR:app:Database connection timeout after 30s",
            "2024-01-15 10:30:42 ERROR Database connection timeout after 30s",
        ),
        "fixture log lines fed to the belief-state parser",
    ),
    "autobot-backend/security/enterprise/security_policy_manager.py": (
        ("Sessions timeout after 30 minutes of inactivity",),
        "session-policy description, not a wait",
    ),
}

#: Files whose only text hit is a comment, not a message. The text derivation sees them and the
#: tree does not, by design; naming them keeps the comparison exact rather than a subset check.
_PROSE_ONLY = frozenset(
    {
        "autobot-backend/api/codebase_analytics/endpoints/pattern_analysis.py",
        "autobot-backend/services/pty_command.py",
        "autobot-backend/utils/celery_reliability.py",
    }
)


def literal_lines(source: str) -> list[str]:
    """The matching line of each non-docstring string literal stating a timeout duration in digits."""
    try:
        tree = parse_cache.parse(source)
    except SyntaxError:
        return []
    skip = _docstring_nodes(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            if _LITERAL.search(node.value):
                found.append(next(ln for ln in node.value.splitlines() if _LITERAL.search(ln)).strip())
    return found


def literal_sites(source: str) -> int:
    """How many non-docstring string literals state a timeout duration in digits."""
    return len(literal_lines(source))


def _scan(root: Path, rels) -> tuple[dict[str, list[str]], set[str]]:
    by_ast: dict[str, list[str]] = {}
    by_text: set[str] = set()
    for rel in rels:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if _LITERAL.search(_SEAM.sub("", text)):
            by_text.add(rel)
        if lines := literal_lines(text):
            by_ast[rel] = lines
    return by_ast, by_text


@functools.lru_cache(maxsize=1)
def _populations() -> tuple[Mapping[str, tuple[str, ...]], frozenset[str]]:
    """Both derivations over the tree: every file is parsed, so once per process, and read-only for its readers."""
    by_ast, by_text = _scan(_ROOT, _examined())
    return MappingProxyType({rel: tuple(lines) for rel, lines in by_ast.items()}), frozenset(by_text)


def _unexplained(rel: str, lines: tuple[str, ...]) -> int:
    """Literals in *rel* that no exclusion accounts for; each must be derived from its constant."""
    excluded = set(_NOT_A_WAIT.get(rel, ((), ""))[0])
    return sum(1 for line in lines if line not in excluded)


def test_no_new_timeout_message_states_a_literal():
    by_ast, _ = _populations()
    grown = {rel: n for rel, lines in by_ast.items() if (n := _unexplained(rel, lines)) > 0}
    assert not grown, (
        f"timeout messages stating a literal duration: {grown}. Build the message from the value the "
        "wait uses (f'... {TIMEOUT_S:.0f}s'), so the two cannot drift (#18056)."
    )


def test_the_exclusions_are_exact():
    by_ast, _ = _populations()
    gone = {rel: [ln for ln in lines if ln not in by_ast.get(rel, [])] for rel, (lines, _why) in _NOT_A_WAIT.items()}
    gone = {rel: lines for rel, lines in gone.items() if lines}
    assert not gone, f"excluded literals no longer in their files: {gone}. Delete the stale exclusion."


def test_the_two_derivations_agree():
    """The text search and the syntax tree must name the same files, or the detector has gone blind."""
    by_ast, by_text = _populations()
    assert not set(by_ast) - by_text, f"tree-only: {sorted(set(by_ast) - by_text)}: the text derivation has gone blind"
    assert by_text - set(by_ast) == _PROSE_ONLY, (
        f"text-only now {sorted(by_text - set(by_ast))}, recorded {sorted(_PROSE_ONLY)}. A new comment or docstring "
        "hit belongs in _PROSE_ONLY; a recorded one that left means a literal was missed or the comment changed."
    )


def test_the_timeout_detector_reads_literals_not_prose():
    assert literal_lines('x = "a\\nTimeout after 5s\\nb"') == ["Timeout after 5s"]
    assert literal_sites('x = "timed out after 30 seconds"') == 1
    assert literal_sites('x = "Timeout after 120 seconds"') == 1
    assert literal_sites('x = "Analysis timeout (5 minutes)"') == 1
    assert literal_sites('x = "failed after 10s timeout"') == 1
    assert literal_sites('x = f"timed out after {T:.0f} seconds"') == 0
    assert literal_sites('def f():\n    """It timed out after 30 seconds once."""\n') == 0
    assert literal_sites('log("timed out after %.0fs", T)') == 0


def test_test_scripts_are_scanned_and_pytest_modules_are_not():
    """Control: a `test_*.py` script is in the population, a `*_test.py` module or `tests/` file is not."""
    assert _TEST_FILE.search("scripts/analysis/test_chat_simple.py") is None
    assert _TEST_FILE.search("pkg/tests/test_x.py") is not None
    assert _TEST_FILE.search("pkg/x_test.py") is not None
    site = 'logger.error("Test timed out after 10 seconds")'
    assert literal_sites(site) == 1  # as the chat-simple timeout assertion did
    assert "autobot-infrastructure/shared/scripts/analysis/test_chat_simple.py" in _source_files(_ROOT)


def test_a_pytest_module_is_excluded_and_a_script_is_not(tmp_path):
    """Contrast: a `test_*.py` importing pytest holds fixtures; one that does not is scanned."""
    (tmp_path / "test_module.py").write_text("import pytest\nx = 'Timed out after 30s'\n", encoding="utf-8")
    (tmp_path / "test_script.py").write_text("x = 'Timed out after 30s'\n", encoding="utf-8")
    assert _is_pytest_module(tmp_path, "test_module.py") is True
    assert _is_pytest_module(tmp_path, "test_script.py") is False
    assert _is_pytest_module(tmp_path, "helper.py") is False


def test_the_population_scan_reports_a_literal_in_a_test_script(tmp_path):
    """Control for the scan itself, not discovery and parsing separately: a script literal is reported."""
    (tmp_path / "test_script.py").write_text("log.error('Test timed out after 10 seconds')\n", encoding="utf-8")
    by_ast, by_text = _scan(tmp_path, ["test_script.py"])
    assert by_ast == {"test_script.py": ["Test timed out after 10 seconds"]}
    assert by_text == {"test_script.py"}


@pytest.mark.parametrize(
    "source",
    [
        'log.error("timed out " "after 30 seconds")\n',
        'log.error(\n    "Request timed "\n    f"out after 30s for {name}"\n)\n',
    ],
    ids=["one-line", "f-string-over-lines"],
)
def test_a_message_split_across_adjacent_literals_is_seen_by_both_derivations(tmp_path, source):
    """#20854: no line of the file spells the message, and both derivations still name the file."""
    (tmp_path / "split.py").write_text(source, encoding="utf-8")
    assert not _LITERAL.search(source), "the case is not split"
    by_ast, by_text = _scan(tmp_path, ["split.py"])
    assert list(by_ast) == ["split.py"]
    assert by_text == {"split.py"}


@pytest.mark.parametrize("constant", ["_PYTHON_PROVISION_TIMEOUT", "_PG_DUMP_TIMEOUT"])
def test_a_code_sync_timeout_is_enforced_and_reported_from_one_constant(constant):
    """#18056: the call that enforces each code_sync timeout and its message read the constant; it is defined once.

    The call is `communicate_or_kill`: a bare `wait_for` leaves the timed-out child running (#23741). For a command
    that root ends itself it is `communicate_within`, which builds on that one (#23744).
    """
    sync = (_ROOT / "autobot-slm-backend/api/code_sync.py").read_text(encoding="utf-8")
    home = (_ROOT / "autobot-slm-backend/api/code_sync_paths.py").read_text(encoding="utf-8")
    assert (
        len(re.findall(rf"{constant}: float = env_float(?:_clamped)?\(", home)) == 1
    ), f"{constant} must be defined once"
    enforced = rf"await communicate_(?:or_kill|within)\(proc, timeout={constant}[,)]"
    assert re.search(enforced, sync), f"no bounded wait that stops the child enforces {constant}"
    assert re.search(rf"timed out after \{{{constant}:g\}}s", sync), f"the message no longer reports {constant}"
    assert f"{constant}: float" not in sync, f"{constant} is redefined in code_sync.py"
