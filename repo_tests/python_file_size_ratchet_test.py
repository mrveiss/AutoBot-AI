# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#14236 — the file-size hook's grandfather list must only ever shrink.

``scripts/check_python_file_size.py`` caps Python files at 600 lines and exempts
those that were already over it. The exemption used to be a bare set of names
with a comment claiming the files were "under active decomposition". Nothing
checked the claim, so the first three exempted modules grew to 1114, 4068 and
4063 lines — up to 6.8x the limit — while the hook reported them clean. A guard
that cannot lose its exemptions stops guarding without ever going red.

These tests pin the ratchet in **both** directions, because only one of them is
obvious:

* the list may not gain an entry, and no ceiling may be raised (the obvious one),
* a file may not grow past ``max(MAX_LINES, min(ceiling, its length at the merge base))`` (#19673), so a shrink
  needs no edit to the shared table and the lines it cut cannot be spent back,
* an entry whose file has dropped to the limit is *removed*, by the post-merge bot (#22748), not by
  the PR that shrank it: the hook passes it and the base gate still bounds the file, so the stale
  entry exempts nothing.

A shrink also has to be locked in, not merely recorded (#14498): ``KNOWN_LARGE`` is pinned to
the files themselves, so the lines a decomposition removed cannot be spent back inside a
stale tolerance. Since #19544 that table is the ONLY record of the ceilings; "no entry added"
and "no ceiling raised" are checked against the same table at the base commit
(``repo_tests/_ratchet_base.py``), which a hand-kept second copy only imitated.

#14547 found the second half of the same defect: ``audit_ceilings`` re-checked
every entry already in the dict, but had no way to discover a file that had
grown past the limit and was never added — ``reconciler.py`` reached 2000+
lines this way, invisible to every audit run that only ever iterated
``KNOWN_LARGE.items()``. The fix walks the tracked-file tree instead, which is
why ``KNOWN_LARGE`` grew from 3 entries to hundreds (it was then mirrored by a hand-kept
``RATCHET_BASELINE``, retired in #19544 for the base-commit check): the walk found
every other file already over the limit with no entry at all, and grandfathering
all of them at their measured size is what makes turning the walk on possible
without also triaging 512 files in the same change (that is #5060's campaign).

The last test is the reach self-check. It runs the hook's own matcher over a
tracked-file enumeration produced by ``git ls-files`` rather than by anything in
the hook, so a matcher that has silently stopped matching cannot pass by
agreeing with a counter that shares its blind spot.
"""

from __future__ import annotations

import ast
import importlib.util
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_table, growth_over_base, raised_entries

from tools.lint import _parse_cache as parse_cache
from tools.lint._file_size_guard import FileSizeGuard
from tools.lint._scan_helpers import TRACKED_PY_FLOOR, tracked_paths

REPO_ROOT = repo_root()
_SCRIPT = REPO_ROOT / "scripts" / "check_python_file_size.py"
_KNOWN_LARGE_SCRIPT = REPO_ROOT / "scripts" / "python_file_size_known_large.py"
_PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"


def _load_known_large_module():
    """Load the data module holding ``KNOWN_LARGE`` (and ``ANNOTATED_AS_LIVE``), by path."""
    spec = importlib.util.spec_from_file_location("python_file_size_known_large", _KNOWN_LARGE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ANNOTATED_AS_LIVE = _load_known_large_module().ANNOTATED_AS_LIVE


# Floor for the tracked-Python enumeration (4958 files at the time of writing).
# An enumeration that returns nothing must not read as "nothing to check".
_TRACKED_PY_FLOOR = TRACKED_PY_FLOOR  # canonical: one measured floor, was a local 3000 (#15928)


def _count_lines(rel: str) -> int | None:
    """Line count for a repo-relative path, or None when it cannot be read."""
    try:
        with (REPO_ROOT / rel).open(encoding="utf-8") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return None


def _load():
    spec = importlib.util.spec_from_file_location("check_python_file_size", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def hook():
    return _load()


def _engine_bindings(guard):
    """The script-level names the engine's own methods stand in for, keyed by binding name."""
    return {
        "_grandfathered_verdict": guard.grandfathered_verdict,
        "verdict": guard.verdict,
        "_vanished_entry_problem": guard.vanished_entry_problem,
        "_report_unmeasured": guard.report_unmeasured,
        "_scan_tracked_files": guard.scan_tracked_files,
        "audit_ceilings": guard.audit_ceilings,
        "_reach_breach_problem": guard.reach_breach_problem,
        "run_audit": guard.run_audit,
    }


def _engine(hook, **config):
    """A ``FileSizeGuard`` built over its OWN namespace -- the engine's injection seam (#17377).

    The engine reads every configuration value and every script-level binding through the namespace
    it is constructed with, so a test supplies ``repo_root``, ``KNOWN_LARGE``, the tracked-file
    enumerator or ``audit_ceilings`` as *config* here instead of patching attributes on the loaded
    script. Nothing is shared with ``hook``, so an engine that stopped honouring its namespace
    (resolving a name through itself or the real script) makes the test read the real tree and fail.
    """
    ns = {
        name: getattr(hook, name)
        for name in (
            "MAX_LINES", "SELF_REL", "EXCLUDED_PREFIXES", "MIN_TRACKED_PY_FILES", "KNOWN_LARGE_FILE",
            "logger", "repo_root", "count_lines", "git_tracked", "normalise", "unmeasured",
            "tracked_python_files",
        )
    }  # fmt: skip
    ns["KNOWN_LARGE"] = dict(hook.KNOWN_LARGE)
    ns.update(config)
    guard = FileSizeGuard(
        ns, floor_name="MIN_TRACKED_PY_FILES", tracked_name="tracked_python_files", summary="%d files, %d grandfathered"
    )
    for name, bound in _engine_bindings(guard).items():
        ns.setdefault(name, bound)
    return SimpleNamespace(**{**ns, "guard": guard})


@pytest.fixture(scope="module")
def tracked_py_files() -> list[str]:
    """Every tracked ``*.py`` path, enumerated by git rather than by the hook."""
    return tracked_paths(REPO_ROOT, "*.py")


# --------------------------------------------------------------------------
# The exemption is a mapping with a ceiling, not a bare name
# --------------------------------------------------------------------------


def test_every_entry_carries_a_ceiling(hook):
    """A name with no number is the defect this issue exists for."""
    assert hook.KNOWN_LARGE, "the list is empty — drop the ratchet tests with it"
    for rel, ceiling in hook.KNOWN_LARGE.items():
        assert isinstance(ceiling, int), f"{rel} has no recorded ceiling"
        assert ceiling > hook.MAX_LINES, f"{rel}: ceiling {ceiling} is not an exemption"


def test_recorded_ceilings_match_the_files_today(hook):
    """The audit is clean on the tree as committed, or the numbers are fiction.

    ``reached`` now counts the whole tracked-file walk (#14547), not
    ``len(KNOWN_LARGE)`` — the walk is meant to cover the tree, so it is
    checked against the same floor ``run_audit`` uses rather than against the
    grandfather list's own size.
    """
    reached, problems = hook.audit_ceilings()
    assert problems == []
    assert reached >= hook.MIN_TRACKED_PY_FILES


# --------------------------------------------------------------------------
# Discovery — the walk finds files KNOWN_LARGE never named (#14547)
# --------------------------------------------------------------------------


def test_audit_discovers_an_unlisted_oversized_file(hook, tmp_path):
    """The exact defect #14547 is for: a file over MAX_LINES with no entry.

    ``audit_ceilings`` used to iterate ``KNOWN_LARGE.items()``, so a file like
    this one — over the limit but never added because nobody noticed it grow
    — was invisible to every audit run forever. Walking the tracked-file list
    instead of the dict is what makes this fail.
    """
    unlisted = "autobot-slm-backend/services/never_added.py"
    engine = _engine(hook, repo_root=lambda: tmp_path, KNOWN_LARGE={}, tracked_python_files=lambda root: [unlisted])
    target = tmp_path / unlisted
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x\n" * (hook.MAX_LINES + 50), encoding="utf-8")

    reached, problems = engine.audit_ceilings()
    assert reached == 1
    assert len(problems) == 1
    assert unlisted in problems[0]
    assert engine.run_audit() == 1


def test_audit_is_clean_for_an_unlisted_compliant_file(hook, tmp_path):
    """A file the walk reaches but that was never over the limit stays silent."""
    compliant = "autobot-slm-backend/services/small.py"
    engine = _engine(hook, repo_root=lambda: tmp_path, KNOWN_LARGE={}, tracked_python_files=lambda root: [compliant])
    target = tmp_path / compliant
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x\n" * 10, encoding="utf-8")

    reached, problems = engine.audit_ceilings()
    assert reached == 1
    assert problems == []


def _pre_commit_python_file_size_excludes() -> set[str]:
    """The ``python-file-size`` hook's own ``exclude:`` prefixes, from the YAML.

    Parsed independently of ``EXCLUDED_PREFIXES`` — building the expectation
    from the same constant the test is meant to check would be true by
    construction and catch nothing.
    """
    config = yaml.safe_load(_PRE_COMMIT_CONFIG.read_text(encoding="utf-8"))
    hooks = [
        hook_cfg
        for repo_cfg in config["repos"]
        for hook_cfg in repo_cfg.get("hooks", [])
        if hook_cfg.get("id") == "python-file-size"
    ]
    assert len(hooks) == 1, f"expected exactly one python-file-size hook, found {len(hooks)}"
    pattern = hooks[0]["exclude"]
    assert pattern.startswith("^(") and pattern.endswith(")"), f"unexpected exclude shape: {pattern}"
    return {prefix.replace("\\.", ".") for prefix in pattern[2:-1].split("|")}


def test_excluded_prefixes_mirror_the_pre_commit_config(hook):
    """The audit's scope matches pre-commit's own exclude (#14547).

    Without this, ``EXCLUDED_PREFIXES`` can drift from
    ``.pre-commit-config.yaml`` silently — three docstrings claiming they
    mirror each other is not a check. Widening or narrowing either without
    the other means the tree walk and the staged-file path stop covering the
    same set of files.
    """
    from_yaml = _pre_commit_python_file_size_excludes()
    assert from_yaml == set(hook.EXCLUDED_PREFIXES), (
        f".pre-commit-config.yaml excludes {sorted(from_yaml)}, "
        f"EXCLUDED_PREFIXES has {sorted(hook.EXCLUDED_PREFIXES)} — keep both in sync."
    )


def test_the_discovery_walk_respects_excluded_prefixes(hook):
    """Behavioural companion to the YAML cross-check above.

    The real walk is exercised too, not just the constant it is built from,
    so a filtering bug inside ``tracked_python_files`` (not just a drifted
    constant) would still be caught.
    """
    root = hook.repo_root()
    tracked = hook.tracked_python_files(root)
    assert tracked, "the real tree walk reached nothing"
    for rel in tracked:
        assert not rel.startswith(hook.EXCLUDED_PREFIXES), rel


# --------------------------------------------------------------------------
# Direction 1 — the list may not grow, and no ceiling may be raised
# --------------------------------------------------------------------------


def _base_known_large() -> dict[str, int]:
    """``KNOWN_LARGE`` as the base commit had it; BaseUnavailable propagates (fail closed)."""
    return base_table(REPO_ROOT, ("scripts/python_file_size_known_large.py",), "KNOWN_LARGE")


def test_no_entry_may_be_added(hook):
    added = set(hook.KNOWN_LARGE) - set(_base_known_large())
    assert added == set(), (
        f"new grandfathered files {sorted(added)} — the exemption list only "
        "shrinks (#14236). Split the file instead of exempting it."
    )


def test_an_entry_singled_out_as_live_keeps_its_note(hook):
    """The table must still say WHY these two are exempt (#14630).

    A re-measure emits `"path": count` and nothing else, erasing every
    hand-written line in the literal it rewrites -- which lost these once.
    Unguarded, the entries then read as anonymous legacy debt.
    """
    lines = _KNOWN_LARGE_SCRIPT.read_text(encoding="utf-8").splitlines()
    for rel, opened_under in ANNOTATED_AS_LIVE.items():
        assert rel in hook.KNOWN_LARGE, f"{rel} is annotated but no longer grandfathered"
        at = next(i for i, line in enumerate(lines) if line.strip().startswith(f'"{rel}":'))
        above = "\n".join(lines[max(0, at - 3) : at])
        assert "#14630" in above and opened_under in above, f"{_KNOWN_LARGE_SCRIPT.name}: {rel} lost its annotation"


def test_no_ceiling_may_exceed_its_baseline(hook):
    """No ceiling is above what the base commit's ``KNOWN_LARGE`` recorded for it."""
    base = _base_known_large()
    raised = {rel: v for rel, v in raised_entries(dict(hook.KNOWN_LARGE), base).items() if rel in base}
    assert raised == {}, (
        f"ceilings raised against the base commit (base, now): {raised}. Split the file instead of "
        "raising its ceiling -- the base commit is the fixed reference a raise cannot move."
    )


def test_no_grandfathered_file_grows_past_the_base(hook):
    """lines(F@HEAD) <= max(MAX_LINES, min(ceiling, base), allowance) per entry; a new file is blocked (#19673)."""
    found = growth_over_base(
        REPO_ROOT, dict(hook.KNOWN_LARGE), allowances=hook.GROWTH_ALLOWANCE, max_lines=hook.MAX_LINES
    )
    assert found == {}, f"grandfathered files grew, or are new, against the merge base: {found}"


def test_every_growth_allowance_is_reasoned_and_small(hook):
    """Each allowance names a grandfathered file, a cap 1-2 lines over its approval base, a reason and approver."""
    for rel, (max_lines, approved_at, reason, approver) in hook.GROWTH_ALLOWANCE.items():
        assert rel in hook.KNOWN_LARGE, f"{rel}: an allowance for a file that is not grandfathered"
        assert 1 <= max_lines - approved_at <= 2 and reason.strip() and approver.strip(), f"{rel}: bad allowance"


def _effective_limit(hook, rel: str, ceiling: int) -> int:
    """What ``verdict`` holds *rel* to: its ceiling, or the cap of its growth allowance when that is higher."""
    return max(ceiling, hook.GROWTH_ALLOWANCE.get(rel, (0,))[0])


def test_growing_past_the_ceiling_fails(hook):
    for rel, ceiling in hook.KNOWN_LARGE.items():
        limit = _effective_limit(hook, rel, ceiling)
        message = hook.verdict(rel, limit + 1)
        assert message is not None, f"{rel} may grow past {limit} unchallenged"
        assert str(limit) in message


def test_a_file_at_its_ceiling_passes(hook):
    """The exemption still exempts; the ratchet is not a blanket ban."""
    for rel, ceiling in hook.KNOWN_LARGE.items():
        assert hook.verdict(rel, ceiling) is None


# --------------------------------------------------------------------------
# Direction 2 — the list LOSES entries (by the post-merge bot), which is the half people forget
# --------------------------------------------------------------------------


def test_an_entry_whose_file_is_now_compliant_passes_and_is_left_to_the_bot(hook):
    """#22748: a PR that shrinks a file to the limit must not edit the shared table.

    A stale entry exempts nothing: ``test_no_grandfathered_file_grows_past_the_base`` still holds the
    file to ``max(MAX_LINES, min(ceiling, base))``, and ``repin-size-ceilings.yml`` drops the entry after the merge.
    The contrast (one line over the ceiling still fails) is ``test_growing_past_the_ceiling_fails``.
    """
    for rel in hook.KNOWN_LARGE:
        assert hook.verdict(rel, hook.MAX_LINES) is None, f"{rel}: a compliant file must not need a table edit"


def test_a_shrunk_file_passes_without_a_table_edit(hook):
    """#19673: a shrink needs no edit to the shared table.

    The lines just cut cannot be spent back because ``test_no_grandfathered_file_grows_past_the_base``
    bounds each file by its length at the merge base, not by the recorded ceiling.
    """
    for rel, ceiling in hook.KNOWN_LARGE.items():
        shrunk = ceiling - 1
        message = hook.verdict(rel, shrunk)
        assert message is None, f"{rel}: {message}"


def test_a_vanished_file_tells_the_developer_no_edit_is_needed(hook, tmp_path):
    """The note for a file that moved or was deleted says the bot drops its entry (#22759)."""
    rel = next(iter(hook.KNOWN_LARGE))
    assert "the post-merge bot drops it" in hook._vanished_entry_problem(rel, tmp_path)


def test_the_audit_surfaces_a_ceiling_violation(hook, tmp_path):
    """Reaching a file is not the same as reporting on it.

    Today's tree is at its ceilings, so a clean audit run cannot distinguish
    "no violations" from "violations discarded". This stages a real breach.
    """
    known = dict(hook.KNOWN_LARGE)
    engine = _engine(hook, repo_root=lambda: tmp_path, KNOWN_LARGE=known, tracked_python_files=lambda root: list(known))
    for rel, ceiling in known.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n" * (ceiling + 5), encoding="utf-8")

    reached, problems = engine.audit_ceilings()
    assert reached == len(known)
    assert len(problems) == len(known)
    assert all("over its recorded ceiling" in problem for problem in problems)
    assert engine.run_audit() == 1


def test_run_audit_fails_when_the_scan_reached_nothing(hook):
    """A scan of nothing must never read as a clean scan."""
    assert _engine(hook, audit_ceilings=lambda: (0, [])).run_audit() == 1


def test_the_audit_does_not_fail_a_vanished_entry_but_an_empty_walk_still_fails(hook, tmp_path):
    """A deleted file is informational (#22759); a walk that reached nothing is still a hard error."""
    known = dict(hook.KNOWN_LARGE)
    engine = _engine(hook, repo_root=lambda: tmp_path, KNOWN_LARGE=known, tracked_python_files=lambda root: [])
    reached, problems = engine.audit_ceilings()
    assert reached == 0
    assert problems == []
    assert engine.run_audit() == 1  # the reach floor, not the vanished entries, fails it


# --------------------------------------------------------------------------
# The ungrandfathered majority still gets the plain 600-line rule
# --------------------------------------------------------------------------


def test_unlisted_files_keep_the_plain_limit(hook):
    unlisted = "autobot-backend/api/definitely_not_grandfathered.py"
    assert hook.verdict(unlisted, hook.MAX_LINES) is None
    assert hook.verdict(unlisted, hook.MAX_LINES + 1).startswith(
        f"{unlisted}: {hook.MAX_LINES + 1} lines (max {hook.MAX_LINES})"
    )


def test_windows_separators_still_match_an_entry(hook):
    for rel, ceiling in hook.KNOWN_LARGE.items():
        limit = _effective_limit(hook, rel, ceiling)
        assert hook.verdict(rel.replace("/", "\\"), limit + 1) is not None


# --------------------------------------------------------------------------
# The findings have to reach a human (#1082)
#
# Writing findings to stdout is banned repo-wide (this comment says so without
# quoting the call, which would put the banned pattern in a file whose job is to
# forbid it). The hook emits through stdlib logging instead. A
# silent conversion is worse than the print it replaced: findings routed to
# logger.debug on a default configuration vanish, and the guard then passes and
# reports nothing while looking like it ran. These pin the output path.
# --------------------------------------------------------------------------


def _oversize(tmp_path: Path, lines: int) -> Path:
    target = tmp_path / "too_big.py"
    target.write_text("x\n" * lines, encoding="utf-8")
    return target


def test_a_violation_is_reported_to_the_developer(hook, tmp_path, caplog):
    """The whole point of the hook: run it on a bad file, see the finding."""
    target = _oversize(tmp_path, hook.MAX_LINES + 7)
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        assert hook.main([str(target)]) == 1
    emitted = "\n".join(record.getMessage() for record in caplog.records)
    assert str(target) in emitted
    assert f"{hook.MAX_LINES + 7} lines (max {hook.MAX_LINES})" in emitted


def test_findings_are_emitted_above_the_lastresort_threshold(hook, tmp_path, caplog):
    """Visible even if nothing ever configured logging.

    ``logging.lastResort`` prints WARNING and above when no handler is found.
    A finding below that level would be swallowed by a bare invocation.
    """
    target = _oversize(tmp_path, hook.MAX_LINES + 1)
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        hook.main([str(target)])
    levels = [record.levelno for record in caplog.records]
    assert levels and min(levels) >= logging.WARNING


def test_audit_problems_are_reported_to_the_developer(hook, tmp_path, caplog):
    engine = _engine(hook, audit_ceilings=lambda: (0, ["ceiling drifted"]))
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        assert engine.run_audit() == 1
    emitted = "\n".join(record.getMessage() for record in caplog.records)
    assert "ceiling drifted" in emitted
    assert min(record.levelno for record in caplog.records) >= logging.WARNING


def test_configure_logging_makes_the_clean_run_visible(hook):
    """The 'all live' line is INFO, so it needs a handler to exist at all."""
    hook.configure_logging(hook.logger)
    assert hook.logger.handlers, "no handler — INFO output would be discarded"
    assert hook.logger.isEnabledFor(logging.INFO)


def test_the_hook_has_no_stdout_calls_left(hook):
    """#1082 — every finding leaves through the logger, none through stdout.

    Structural, not textual: the banned name is assembled by implicit string
    concatenation so this fixture cannot trip the very lint it is checking, and
    the self-guard below fails if that assembly is ever fat-fingered into a
    needle that matches nothing.
    """
    banned = "pri" "nt"
    assert len(banned) == 5 and banned.endswith("nt"), "needle assembly broke"
    tree = parse_cache.parse(_SCRIPT.read_text(encoding="utf-8"))
    calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == banned
    ]
    assert calls == [], f"stdout calls remain at lines {calls}"


# --------------------------------------------------------------------------
# A file that was never measured is not a file that passed (#14975)
#
# ``count_lines`` returns None for missing, unreadable and not-a-file alike.
# ``audit_ceilings`` has always called that a finding; ``main`` — the path every
# commit takes — used to ``continue`` past it and exit 0, so the gate reported
# "within the limit" about a file it never opened. Same condition, same module,
# opposite verdicts. These pin the commit path to the audit path's answer.
# --------------------------------------------------------------------------


def test_an_unreadable_argument_is_reported_not_skipped(hook, tmp_path, caplog):
    """The fail-open itself: a path the hook cannot open must go red."""
    never_opened = tmp_path / "never_opened.py"
    assert not never_opened.exists(), "the probe must be unreadable to prove anything"
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        assert hook.main([str(never_opened)]) == 1
    emitted = "\n".join(record.getMessage() for record in caplog.records)
    assert str(never_opened) in emitted, "the finding never named the file"
    assert "never measured" in emitted


def test_the_unmeasured_finding_is_not_dressed_as_a_size_violation(hook, tmp_path, caplog):
    """Exit 1 alone cannot tell this defect from an ordinary oversize file.

    Without this, a fix that reported every unreadable path as "601 lines (max
    600)" would satisfy the exit code and mislead the developer about the cause.
    """
    never_opened = tmp_path / "never_opened.py"
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        hook.main([str(never_opened)])
    emitted = "\n".join(record.getMessage() for record in caplog.records)
    assert f"(max {hook.MAX_LINES})" not in emitted
    assert min(record.levelno for record in caplog.records) >= logging.WARNING


def test_a_compliant_file_still_passes_the_commit_path(hook, tmp_path):
    """The other direction: the fix must not turn every clean commit red."""
    target = tmp_path / "small.py"
    target.write_text("x\n" * (hook.MAX_LINES - 1), encoding="utf-8")
    assert hook.main([str(target)]) == 0


def test_a_non_utf8_file_is_unmeasured_rather_than_measured(hook, tmp_path, caplog):
    """The fourth cause the finding names, and the one the walk added (#14547).

    ``count_lines`` catches ``UnicodeDecodeError`` as well as ``OSError``, so a
    ``.py`` that does not decode reaches ``unmeasured`` too. The probe is
    deliberately longer than MAX_LINES: if anything ever measured it instead,
    the size verdict would fire and this would catch that rather than agreeing
    with it.
    """
    undecodable = tmp_path / "latin1.py"
    undecodable.write_bytes(b"# \xff\xfe caf\xe9\n" * (hook.MAX_LINES + 1))
    with caplog.at_level(logging.DEBUG, logger=hook.logger.name):
        assert hook.main([str(undecodable)]) == 1
    emitted = "\n".join(record.getMessage() for record in caplog.records)
    assert "never measured" in emitted
    assert f"(max {hook.MAX_LINES})" not in emitted


# --------------------------------------------------------------------------
# Reach — did the matcher actually reach anything?
# --------------------------------------------------------------------------


def test_enumeration_reaches_the_repo(tracked_py_files):
    """Guards the reach check below: an empty list would agree with anything."""
    assert len(tracked_py_files) >= _TRACKED_PY_FLOOR


def test_matcher_reaches_every_entry_over_a_tracked_enumeration(hook, tracked_py_files):
    """Run the hook's matcher over paths git produced, not paths the hook knows.

    Counting the entries the hook thinks it has would share the matcher's blind
    spot exactly: if a future rewrite changes the key form, both the matcher and
    a dict-derived counter stop matching and agree that all is well. Driving the
    matcher from an independent enumeration cannot agree that way.
    """
    # One line over the limit is loud for an unlisted file (no entry, over MAX_LINES) and silent for an entry
    # (its ceiling sits above the limit), so the probe identifies membership from the matcher alone; a count at
    # the limit would be silent for both (#22748) and prove nothing.
    matched = [rel for rel in tracked_py_files if hook.verdict(rel, hook.MAX_LINES + 1) is None]
    # An entry whose file git no longer tracks is the bot's to drop, not a matcher miss (#22759).
    expected = sorted(rel for rel in hook.KNOWN_LARGE if rel in set(tracked_py_files))
    assert sorted(matched) == expected, (
        f"matcher reached {len(matched)} of {len(hook.KNOWN_LARGE)} entries over "
        f"{len(tracked_py_files)} tracked files: {sorted(matched)}"
    )
