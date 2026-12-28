# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#13597/#14956 — one severity vocabulary, and no bare literals growing back beside it.

Split from ``enum_union_guard_test.py`` (#20820), which keeps the command-risk,
secret and backup unions and the scan that finds a regrown enum. Held here: the
``"severity": "<literal>"`` ratchet, the canonical ``Severity`` member set and its
score ladder, and what the sanitizers store.

Two traps this file is deliberately built against:

* *A guard fed a hand-written list guards that list only.* The severity-literal
  ratchet derives its population from the tree with the same matcher the count
  came from, and floors the file enumeration.
* *A sweep that edits by pattern edits prose too.* #14956's regex conversion
  rewrote a literal inside a docstring's ```json response body, producing
  documentation no reader could copy. The matcher reads raw text, so a file with a
  literal in prose is listed in ``DELIBERATE_SEVERITY_LITERALS``, never rewritten,
  and ``test_no_enum_read_was_written_inside_a_string`` fails if an enum read lands
  inside a string constant again.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from repo_tests._auto_tools_loader import load_auto_tool
from repo_tests._paths import repo_root
from repo_tests.enum_union_guard_test import _members, _tracked_python_files

from autobot_shared.status_enums import RiskLevel, Severity
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import TRACKED_PY_FLOOR

REPO_ROOT = repo_root()

# --------------------------------------------------------------------------
# #13597 — the severity literals may not grow back
# --------------------------------------------------------------------------

# Bare `"severity": "<literal>"` dict entries. #14956 converted the in-process
# producers to canonical `Severity` members; what remains is ratcheted so the
# population can neither grow nor silently vanish.
_SEVERITY_LITERAL = re.compile(r"""["']severity["']\s*:\s*["'][A-Za-z_]+["']""")

# #13597 filed this at 119; it had grown to 169 before the ratchet stopped it.
# #14956 converted 144 of those 169, leaving only the entries below. Lower it as
# literals are converted; never raise it.
SEVERITY_LITERAL_CEILING = 25

# Floor for the literal population itself. Zero must FAIL, not read as clean —
# a matcher that stopped matching, a moved root, or an `OSError` swallowed per
# file would all otherwise report a spotless tree. Set just under the ceiling so
# converting one of the entries below is a deliberate edit of this guard rather
# than a silent drift.
SEVERITY_LITERAL_FLOOR = 20

# The files where a bare literal is the RIGHT thing to write, and why. Two
# reasons qualify, and nothing else does: the value crosses an external
# boundary, or the line is documentation prose rather than a producer.
DELIBERATE_SEVERITY_LITERALS = {
    # --- external boundary: writing the enum would assert it against itself ---
    # Inbound Prometheus Alertmanager webhook payloads. The literal is the
    # third party's label, replayed verbatim.
    "autobot-backend/monitoring/alertmanager_webhook_test.py",
    "autobot-backend/api/webhook_authentication_security_test.py",
    # NOAA/NWS alert feed. `properties.severity` is the CAP vocabulary
    # (Extreme/Severe/Moderate/Minor/Unknown), passed straight through by
    # NOAASource — a different taxonomy that happens to share the field name.
    "autobot-backend/tests/test_osint_engine.py",
    # --- documentation prose: the line is read, not executed ---
    # Graph node properties are caller-supplied key/value data; the docstring
    # example illustrates the shape, it does not produce a severity.
    "autobot-backend/autobot_memory_graph/property_graph.py",
    "autobot-backend/autobot_memory_graph/property_graph_mixin.py",
    # A ```json response body inside the endpoint docstring. #14956's first
    # sweep rewrote this one to an enum read and produced invalid JSON in the
    # documentation — see test_no_enum_read_was_written_inside_a_string below,
    # which exists because of it.
    "autobot-backend/api/knowledge_grounding.py",
}


def _severity_literal_hits() -> list[tuple[str, str]]:
    """(file, matched text) for every bare severity literal under the roots."""
    hits = []
    for rel in _tracked_python_files():
        if not (rel.startswith("autobot-backend/") or rel.startswith("autobot_shared/")):
            continue
        try:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _SEVERITY_LITERAL.finditer(text):
            hits.append((rel, match.group(0)))
    return hits


def test_the_file_list_reaches_the_repo():
    """Held here too, so this module does not depend on another one's test having run."""
    assert len(_tracked_python_files()) >= TRACKED_PY_FLOOR


def _banned_shape(quote: str, value: str) -> str:
    """Build a string this file's own matcher matches, without writing one.

    Spelling the shape out as a literal would plant an offender inside the very
    guard that bans it — the trap that has bitten fixtures in this repo before.
    ``test_this_guard_does_not_trip_its_own_matcher`` pins that it stays true.
    """
    key = quote + "severity" + quote
    return "{" + key + ": " + quote + value + quote + "}"


def test_the_severity_literal_matcher_still_matches():
    """A regex that stopped matching would report a clean tree (#13597)."""
    assert _SEVERITY_LITERAL.search(_banned_shape('"', "high"))
    assert _SEVERITY_LITERAL.search(_banned_shape("'", "critical"))
    assert _SEVERITY_LITERAL.search(_banned_shape('"', "warning"))
    assert not _SEVERITY_LITERAL.search('{"severity": severity_value}')
    assert not _SEVERITY_LITERAL.search('{"severity": Severity.HIGH.value}')


def test_this_guard_does_not_trip_its_own_matcher():
    """The self-guard for the fixture trap, asserted rather than trusted.

    ``repo_tests/`` is outside the scanned roots today, so a literal here would
    be invisible; the moment the roots widen, the guard would start reporting
    itself. Assemble fixtures, never spell them.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    assert not _SEVERITY_LITERAL.search(source), (
        "this guard file contains a literal its own matcher bans — assemble it "
        "from fragments with _banned_shape() instead"
    )


def test_bare_severity_literals_do_not_grow():
    hits = _severity_literal_hits()
    assert len(hits) >= SEVERITY_LITERAL_FLOOR, (
        f"#14956: the sweep found only {len(hits)} severity literals (floor "
        f"{SEVERITY_LITERAL_FLOOR}). The sweep no longer finds what it is meant "
        f"to scan — a broken matcher or a moved root, not a clean tree. If an "
        f"entry in DELIBERATE_SEVERITY_LITERALS was genuinely converted, drop "
        f"it from that set and lower both bounds in the same commit."
    )
    assert len(hits) <= SEVERITY_LITERAL_CEILING, (
        f"#13597/#14956: bare severity literals grew to {len(hits)} (ceiling "
        f"{SEVERITY_LITERAL_CEILING}). Use autobot_shared.status_enums.Severity."
    )


def test_no_new_file_carries_a_bare_severity_literal():
    """The ceiling alone would let one file shed a literal while another gained one."""
    offenders = {rel for rel, _ in _severity_literal_hits()}
    assert offenders, "matcher reached nothing — broken matcher, not a clean tree"
    unexpected = offenders - DELIBERATE_SEVERITY_LITERALS
    assert not unexpected, (
        f"#14956: bare severity literals reappeared in {sorted(unexpected)}. Use "
        f"autobot_shared.status_enums.Severity, or add the file to "
        f"DELIBERATE_SEVERITY_LITERALS with the boundary it crosses."
    )


def test_every_deliberate_severity_literal_file_still_has_one():
    """A stale allowlist entry exempts nothing and hides that it exempts nothing."""
    offenders = {rel for rel, _ in _severity_literal_hits()}
    stale = DELIBERATE_SEVERITY_LITERALS - offenders
    assert not stale, (
        f"#14956: these files no longer carry a bare severity literal, so their "
        f"exemption is dead weight — remove them from "
        f"DELIBERATE_SEVERITY_LITERALS: {sorted(stale)}"
    )


@pytest.mark.parametrize(
    ("rel", "alias"),
    [
        ("autobot-backend/utils/monitoring_alerts.py", "AlertSeverity"),
        ("autobot_shared/error_boundaries/types.py", "ErrorSeverity"),
    ],
)
def test_the_severity_aliases_still_point_at_the_canonical_enum(rel, alias):
    """#13597's first half, already landed — assert it stayed landed.

    Read by AST: importing these pulls the whole backend app in. The assertion
    is on the binding, so re-declaring a local ``class AlertSeverity(Enum)``
    fails here even though the name would still exist.
    """
    path = REPO_ROOT / rel
    assert path.exists(), f"#13597: {rel} is gone — the guard has no target"
    tree = parse_cache.parse(path.read_text(encoding="utf-8"))
    bindings = [
        node.value.id
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id == alias
    ]
    redeclared = [node.name for node in tree.body if isinstance(node, ast.ClassDef) and node.name == alias]
    assert not redeclared, f"#13597: {alias} was re-declared as its own enum in {rel}"
    assert bindings == ["Severity"], f"#13597: {alias} in {rel} is bound to {bindings or 'nothing'}, not Severity"


def test_the_canonical_severity_still_carries_every_aliased_member():
    """The aliases are only safe while Severity is a superset of both forks."""
    for name in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
        assert hasattr(Severity, name), f"#13597: Severity lost {name}"


# --------------------------------------------------------------------------
# #14956 — the three rungs the vocabulary was missing, and the ladder it kept
# --------------------------------------------------------------------------

# The full vocabulary after #14956. WARNING, DEGRADED and ERROR were NOT folded
# into a neighbouring rung: each is already emitted across a boundary that would
# change if it moved — a Prometheus label, an API response field, and an audit
# finding grade respectively. See the Severity docstring for the evidence.
SEVERITY_VOCABULARY = {
    ("UNKNOWN", "unknown"),
    ("INFO", "info"),
    ("MINIMAL", "minimal"),
    ("LOW", "low"),
    ("WARNING", "warning"),
    ("MEDIUM", "medium"),
    ("DEGRADED", "degraded"),
    ("HIGH", "high"),
    ("ERROR", "error"),
    ("CRITICAL", "critical"),
}

# The rungs numeric risk grading maps onto — the enum exactly as it stood BEFORE
# #14956, in order. Bug-prediction endpoints build their risk distribution from
# this, so it is a shipped API response key set, not an implementation detail.
SEVERITY_SCORE_LADDER = ("unknown", "info", "minimal", "low", "medium", "high", "critical")


def test_severity_is_exactly_the_vocabulary_union():
    assert _members(Severity) == SEVERITY_VOCABULARY


@pytest.mark.parametrize("name", sorted(name for name, _ in SEVERITY_VOCABULARY))
def test_every_severity_rung_is_present_by_name(name):
    """Presence, one rung at a time, so a loss names itself."""
    assert hasattr(Severity, name), f"#14956: Severity lost {name}"


def test_the_wire_spellings_of_the_added_rungs_resolve():
    """Values already on the wire before they had an enum member.

    ``warning`` is a Prometheus label the monitor publishes, ``degraded`` is
    serialised into the causal-analysis response, ``error`` is the grade the
    capability audit counts findings at.
    """
    assert Severity("warning") is Severity.WARNING
    assert Severity("degraded") is Severity.DEGRADED
    assert Severity("error") is Severity.ERROR


def test_the_score_ladder_is_untouched_by_the_added_vocabulary():
    """#14956's blast-radius guard: adding rungs must not reshape a response."""
    ladder = Severity.score_ladder()
    assert tuple(level.value for level in ladder) == SEVERITY_SCORE_LADDER
    assert set(ladder) < set(Severity), "the ladder must stay a strict subset"


def test_the_risk_distribution_keys_did_not_gain_the_added_rungs():
    """Asserted as the endpoints build it, not as the enum declares it.

    ``{level.value: 0 for level in RiskLevel}`` is what the bug-prediction
    endpoints shipped. Left iterating the enum, #14956 would have added three
    always-zero buckets to a live API response.
    """
    distribution = {level.value: 0 for level in RiskLevel.score_ladder()}
    assert tuple(distribution) == SEVERITY_SCORE_LADDER
    for added in ("warning", "degraded", "error"):
        assert added not in distribution, f"#14956: {added} leaked into the risk distribution"


def test_the_severity_scale_is_strictly_ascending_over_the_whole_vocabulary():
    """A rung inserted at the wrong height silently reorders every comparison."""
    scores = [Severity.to_score(level) for level in Severity]
    assert scores == sorted(scores)
    assert len(set(scores)) == len(scores), "two rungs share a score"
    assert Severity.to_score(Severity.LOW) < Severity.to_score(Severity.WARNING)
    assert Severity.to_score(Severity.WARNING) < Severity.to_score(Severity.MEDIUM)
    assert Severity.to_score(Severity.MEDIUM) < Severity.to_score(Severity.DEGRADED)
    assert Severity.to_score(Severity.HIGH) < Severity.to_score(Severity.ERROR)
    assert Severity.to_score(Severity.ERROR) < Severity.to_score(Severity.CRITICAL)


def test_from_score_still_returns_only_ladder_rungs():
    """Grading behaviour is unchanged: the added rungs are vocabulary, not output."""
    graded = {Severity.from_score(step / 100) for step in range(0, 101)}
    assert graded, "the sweep graded nothing"
    assert graded <= set(Severity.score_ladder())


# --------------------------------------------------------------------------
# #14956 — the sanitizers store the enum VALUE, never the member NAME
# --------------------------------------------------------------------------

# All three graded findings as "HIGH"/"CRITICAL"/"MEDIUM" — the member *name*
# in a field that carries the *value*. Anything comparing a finding against
# ``Severity.HIGH.value`` silently matched none of them.
_SANITIZERS = (
    "autobot-backend/code_analysis/auto-tools/security_sanitizer.py",
    "autobot-backend/code_analysis/auto-tools/security_deep_sanitizer.py",
    "autobot-backend/code_analysis/auto-tools/playwright_sanitizer.py",
)


def _severity_dict_values(path: Path) -> list[ast.expr]:
    """Every ``"severity": <expr>`` dict entry in one module, by AST.

    Read rather than imported: these are standalone CLI scripts that mutate
    ``sys.path`` at import time, and this guard must not depend on that.
    """
    tree = parse_cache.parse(path.read_text(encoding="utf-8"))
    return [
        value
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values)
        if isinstance(key, ast.Constant) and key.value == "severity"
    ]


@pytest.mark.parametrize("rel", _SANITIZERS)
def test_no_sanitizer_grades_a_finding_with_a_member_name(rel):
    path = REPO_ROOT / rel
    assert path.exists(), f"#14956: {rel} is gone — the guard has no target"
    values = _severity_dict_values(path)
    assert values, f"#14956: no severity field found in {rel} — the scan missed it"
    constants = [node.value for node in values if isinstance(node, ast.Constant)]
    for value in constants:
        assert value in {level.value for level in Severity}, (
            f"#14956: {rel} grades a finding {value!r}, which is not a Severity "
            f"value. Member names ('HIGH') are not values ('high')."
        )


def _load_tool_base():
    """Load the auto-tools skeleton by path, its ``_bootstrap`` included, whatever ran before (#23191)."""
    return load_auto_tool("tool_base", "autobot_auto_tools_base")


def test_the_report_vocabulary_lives_in_one_place_and_reads_canonical_values():
    """Three copies of the same icon table became one, keyed on the enum."""
    base = _load_tool_base()
    assert base.SEVERITY_REPORT_ORDER, "the report ladder is empty"
    assert set(base.SEVERITY_REPORT_ORDER) <= set(Severity)
    ranked = [Severity.to_score(level) for level in base.SEVERITY_REPORT_ORDER]
    assert ranked == sorted(ranked, reverse=True), "the report ladder is not worst-first"
    for level in base.SEVERITY_REPORT_ORDER:
        assert base.severity_icon(level.value) == base.SEVERITY_REPORT_ICONS[level]


def test_the_rendered_report_text_survived_the_value_change():
    """#14956 changed what is stored, deliberately not what a reader sees."""
    base = _load_tool_base()
    assert base.severity_label(Severity.HIGH.value) == "HIGH"
    assert base.severity_label(Severity.CRITICAL.value) == "CRITICAL"
    assert base.severity_icon("not-a-severity") == base.UNRANKED_SEVERITY_ICON
    assert base.severity_label("not-a-severity") == "not-a-severity"


# --------------------------------------------------------------------------
# #14956 — an enum read must never be written INSIDE a string
# --------------------------------------------------------------------------

# The sweep's own regression, caught by CI and pinned here. Rewriting every
# `"severity": "<literal>"` by regex also rewrote one inside an endpoint
# docstring, turning a documented ```json response body into invalid JSON that
# no reader could copy. A docstring is prose: it is exempt from the ratchet, not
# a target for it. Any file with a literal in prose belongs in
# DELIBERATE_SEVERITY_LITERALS instead.
_ENUM_READ_IN_PROSE = re.compile(r"\bSeverity\.[A-Z_]+\.value")

# Floor for this scan. Counted from the modules that actually mention the enum,
# so an import that stops resolving cannot quietly empty the walk.
_ENUM_MENTION_FLOOR = 25


def _modules_mentioning_severity() -> list[tuple[str, str]]:
    """(path, source) for every module under the roots that names the enum."""
    found = []
    for rel in _tracked_python_files():
        if not (rel.startswith("autobot-backend/") or rel.startswith("autobot_shared/")):
            continue
        try:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        if "Severity." in text:
            found.append((rel, text))
    return found


def test_the_prose_scan_reaches_the_modules_that_use_the_enum():
    """An empty walk would agree that no docstring was ever mangled."""
    mentions = _modules_mentioning_severity()
    assert len(mentions) >= _ENUM_MENTION_FLOOR, (
        f"#14956: only {len(mentions)} modules mention Severity (floor "
        f"{_ENUM_MENTION_FLOOR}) — the scan is broken, not the tree"
    )


def test_no_enum_read_was_written_inside_a_string():
    offenders = []
    for rel, text in _modules_mentioning_severity():
        try:
            tree = parse_cache.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if _ENUM_READ_IN_PROSE.search(node.value):
                offenders.append(f"{rel}:{node.lineno}")
    assert not offenders, (
        f"#14956: an enum read was written inside a string literal at "
        f"{sorted(offenders)}. Prose that shows a severity keeps the plain "
        f"value; add the file to DELIBERATE_SEVERITY_LITERALS instead."
    )
