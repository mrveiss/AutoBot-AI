# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for tools/lint/_file_size_guard.py — the shared core of the three file-size gates (#18954).

The per-language ratchet tests drive the core through the real scripts and the real
tree. These drive it directly against a fake namespace and a temporary tree, so each
rule has a contrast pair that does not depend on the repository's current contents.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from autobot_shared.isolated_git import git, make_repo  # noqa: E402

_CORE_PATH = Path(__file__).parent / "_file_size_guard.py"
_spec = importlib.util.spec_from_file_location("_file_size_guard_under_test", _CORE_PATH)
assert _spec is not None and _spec.loader is not None
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

MAX = 3


class _Log:
    """Records what the guard logs, by level."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.infos: list[str] = []
        self.warnings: list[str] = []

    def error(self, fmt: str, *args) -> None:
        self.errors.append(fmt % args)

    def info(self, fmt: str, *args) -> None:
        self.infos.append(fmt % args)

    def warning(self, fmt: str, *args) -> None:
        self.warnings.append(fmt % args)


def _guard(root: Path, known_large=None, tracked=None, floor=0, table: Path | None = None):
    """A FileSizeGuard over a fake script namespace, bound the way the real scripts bind it."""
    ns = {
        "MAX_LINES": MAX,
        "KNOWN_LARGE": dict(known_large or {}),
        "SELF_REL": "scripts/fake.py",
        "EXCLUDED_PREFIXES": ("skip/",),
        "MIN_FAKE": floor,
        "logger": _Log(),
        "repo_root": lambda: root,
        "tracked_fake": lambda _root: list(tracked or []),
        "count_lines": core.count_lines,
        "unmeasured": core.unmeasured,
        "KNOWN_LARGE_FILE": table,
    }
    guard = core.FileSizeGuard(ns, floor_name="MIN_FAKE", tracked_name="tracked_fake", summary="ok %d %d")
    ns.update(
        _grandfathered_verdict=guard.grandfathered_verdict,
        verdict=guard.verdict,
        _vanished_entry_problem=guard.vanished_entry_problem,
        _report_unmeasured=guard.report_unmeasured,
        _scan_tracked_files=guard.scan_tracked_files,
        audit_ceilings=guard.audit_ceilings,
        _reach_breach_problem=guard.reach_breach_problem,
    )
    return guard, ns


def _write(root: Path, rel: str, lines: int) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("x\n" * lines, encoding="utf-8")


def test_a_file_over_the_ceiling_fails_and_one_at_it_passes(tmp_path):
    guard, _ = _guard(tmp_path)
    assert f"{MAX + 1} lines (max {MAX})" in guard.verdict("new.py", MAX + 1)
    assert guard.verdict("new.py", MAX) is None  # `>` not `>=` on MAX_LINES


def test_a_grandfathered_file_that_grew_fails_and_one_at_its_size_passes(tmp_path):
    guard, _ = _guard(tmp_path, known_large={"old.py": 10})
    assert "over its recorded ceiling of 10" in guard.verdict("old.py", 11)
    assert guard.verdict("old.py", 10) is None


def test_a_grandfathered_file_under_its_ceiling_passes_without_touching_the_table(tmp_path):
    """#19673: a shrink must not need an edit to the shared table; the merge base gates it instead."""
    guard, _ = _guard(tmp_path, known_large={"old.py": 10})
    assert guard.verdict("old.py", 9) is None
    assert guard.verdict("old.py", MAX + 1) is None
    assert "over its recorded ceiling" in guard.verdict("old.py", 11)  # contrast: growth still fails


def test_repin_lowers_ints_only_and_drops_compliant_entries(tmp_path):
    table = tmp_path / "table.py"
    table.write_text(
        'KNOWN_LARGE = {\n    "a.py": 10,  # keep me\n    # note\n    "b.py": 9,\n'
        '    "c.py": 8,\n    "gone.py": 7,\n    "d.py": 6,\n}\n',
        encoding="utf-8",
    )
    known = {"a.py": 10, "b.py": 9, "c.py": 8, "gone.py": 7, "d.py": 6}
    tracked = ["a.py", "b.py", "c.py", "gone.py", "d.py"]  # gone.py is tracked but absent on disk: unreadable
    guard, ns = _guard(tmp_path, known_large=known, tracked=tracked, table=table)
    for rel, n in {"a.py": 6, "b.py": 9, "c.py": MAX, "d.py": 7}.items():  # d.py grew: never raised
        _write(tmp_path, rel, n)
    assert guard.repin_ceilings() == 0
    assert table.read_text(encoding="utf-8") == (
        'KNOWN_LARGE = {\n    "a.py": 6,  # keep me\n    # note\n    "b.py": 9,\n'
        '    "gone.py": 7,\n    "d.py": 6,\n}\n'
    )
    assert any("gone.py" in w for w in ns["logger"].warnings)


def test_a_listed_file_at_or_under_max_lines_passes_even_with_a_lower_ceiling(tmp_path):
    guard, _ = _guard(tmp_path, known_large={"old.py": 1})
    assert guard.verdict("old.py", MAX) is None  # ceiling below the size, but at the limit: compliant
    assert "over its recorded ceiling" in guard.verdict("old.py", MAX + 1)  # contrast: over both still fails


def test_a_grandfathered_file_now_compliant_passes_and_the_bot_drops_its_entry(tmp_path):
    guard, _ = _guard(tmp_path, known_large={"old.py": 10})
    assert guard.verdict("old.py", MAX) is None  # at the limit is compliant: no table edit by the PR (#22748)
    assert guard.verdict("old.py", 11) is not None  # contrast: over the recorded ceiling still fails
    assert guard.verdict("old.py", MAX + 1) is None  # still over the limit and under the ceiling: fine


def test_known_large_keys_match_backslash_paths(tmp_path):
    """normalise() makes a Windows-style path find its forward-slash entry."""
    guard, _ = _guard(tmp_path, known_large={"a/old.py": 10})
    assert guard.verdict("a\\old.py", 11) is not None
    assert core.normalise("a\\b.py") == "a/b.py"


def test_count_lines_counts_and_reports_unreadable_as_none(tmp_path):
    _write(tmp_path, "ok.py", 4)
    (tmp_path / "bin.py").write_bytes(b"\xff\xfe\x00bad\n")
    assert core.count_lines(tmp_path / "ok.py") == 4
    assert core.count_lines(tmp_path / "bin.py") is None  # non-UTF-8: UnicodeDecodeError, not OSError
    assert core.count_lines(tmp_path / "missing.py") is None


def test_an_unreadable_file_is_a_finding_and_does_not_count_as_reached(tmp_path):
    _write(tmp_path, "ok.py", 1)
    (tmp_path / "bin.py").write_bytes(b"\xff\xfe\x00bad\n")
    guard, _ = _guard(tmp_path)
    reached, seen, problems = guard.scan_tracked_files(tmp_path, ["ok.py", "bin.py"])
    assert reached == 1
    assert seen == {"ok.py", "bin.py"}  # seen, so it is not also called moved-or-deleted
    assert len(problems) == 1 and problems[0].startswith("bin.py: could not be read")


def test_a_readable_compliant_tree_has_no_findings(tmp_path):
    _write(tmp_path, "ok.py", MAX)
    guard, _ = _guard(tmp_path)
    assert guard.scan_tracked_files(tmp_path, ["ok.py"]) == (1, {"ok.py"}, [])


def test_audit_ceilings_notes_but_does_not_fail_an_entry_the_walk_never_reached(tmp_path):
    """#22759: a deleted grandfathered file needs no table edit; the audit logs it and passes."""
    _write(tmp_path, "ok.py", 1)
    guard, ns = _guard(tmp_path, known_large={"gone.py": 10}, tracked=["ok.py"])
    reached, problems = guard.audit_ceilings()
    assert (reached, problems) == (1, [])
    assert len(ns["logger"].infos) == 1 and ns["logger"].infos[0].startswith("gone.py: not found by the tracked-file")
    assert guard.run_audit() == 0


def test_a_renamed_grandfathered_file_still_fails_at_its_new_path(tmp_path):
    """Contrast: the old path vanishes quietly, but the new path is not grandfathered, so it is over the limit."""
    _write(tmp_path, "moved.py", MAX + 1)
    guard, _ = _guard(tmp_path, known_large={"old.py": 10}, tracked=["moved.py"])
    _, problems = guard.audit_ceilings()
    assert [p.split(":")[0] for p in problems] == ["moved.py"]


def test_an_unreadable_tracked_entry_is_still_a_finding_and_is_never_dropped(tmp_path):
    table = tmp_path / "table.py"
    table.write_text('KNOWN_LARGE = {\n    "locked.py": 10,\n    "gone.py": 10,\n}\n', encoding="utf-8")
    known = {"locked.py": 10, "gone.py": 10}
    guard, ns = _guard(tmp_path, known_large=known, tracked=["locked.py", "ok.py"], table=table)
    _write(tmp_path, "ok.py", 1)
    (tmp_path / "locked.py").mkdir()  # tracked, but not a readable file
    _, problems = guard.audit_ceilings()
    assert len(problems) == 1 and "never measured" in problems[0]
    assert guard.repin_ceilings() == 0
    assert table.read_text(encoding="utf-8") == 'KNOWN_LARGE = {\n    "locked.py": 10,\n}\n'
    assert any("locked.py" in w for w in ns["logger"].warnings)


def test_repin_drops_nothing_when_the_walk_is_empty_short_or_failed(tmp_path):
    text = 'KNOWN_LARGE = {\n    "a.py": 10,\n}\n'
    table = tmp_path / "table.py"
    table.write_text(text, encoding="utf-8")
    _write(tmp_path, "a.py", 1)
    for tracked, floor in (([], 0), (["a.py"], 5)):  # empty walk; walk under the reach floor
        guard, ns = _guard(tmp_path, known_large={"a.py": 10}, tracked=tracked, floor=floor, table=table)
        assert guard.repin_ceilings() == 1
        assert table.read_text(encoding="utf-8") == text and "nothing dropped" in ns["logger"].errors[0]
    guard, ns = _guard(tmp_path, known_large={"a.py": 10}, tracked=["a.py"], table=table)

    def _boom(_root):
        raise core.subprocess.CalledProcessError(128, "git ls-files")

    ns["tracked_fake"] = _boom
    assert guard.repin_ceilings() == 1
    assert table.read_text(encoding="utf-8") == text and "walk failed" in ns["logger"].errors[0]


def test_untracked_among_tells_a_deleted_path_from_a_tracked_one(tmp_path):
    make_repo(tmp_path)
    _write(tmp_path, "kept.py", 1)
    git(tmp_path, "add", "kept.py")
    assert core.untracked_among(tmp_path, ["kept.py", "gone.py"]) == {"gone.py"}
    assert core.untracked_among(tmp_path, []) == set()


def test_audit_ceilings_finds_an_oversized_file_nobody_listed(tmp_path):
    _write(tmp_path, "big.py", MAX + 1)
    guard, _ = _guard(tmp_path, tracked=["big.py"])
    _, problems = guard.audit_ceilings()
    assert [p.split(":")[0] for p in problems] == ["big.py"]


def test_run_audit_reports_a_reach_breach_below_the_floor_but_not_at_it(tmp_path):
    _write(tmp_path, "a.py", 1)
    _write(tmp_path, "b.py", 1)
    guard, ns = _guard(tmp_path, tracked=["a.py", "b.py"], floor=3)
    assert guard.run_audit() == 1
    assert "reach check: the tree walk reached 2 tracked file(s)" in ns["logger"].errors[0]
    guard, ns = _guard(tmp_path, tracked=["a.py", "b.py"], floor=2)
    assert guard.run_audit() == 0
    assert ns["logger"].errors == [] and ns["logger"].infos == ["ok 2 0"]


def test_check_paths_skips_excluded_prefixes_and_rules_on_the_rest(tmp_path):
    _write(tmp_path, "skip/big.py", MAX + 5)
    _write(tmp_path, "big.py", MAX + 5)
    guard, ns = _guard(tmp_path)
    assert guard.check_paths(["skip/big.py"]) == 0
    assert guard.check_paths(["big.py"]) == 1
    assert ns["logger"].errors and ns["logger"].errors[0].startswith("big.py:")


def test_check_paths_treats_a_missing_staged_file_as_a_finding(tmp_path):
    guard, ns = _guard(tmp_path)
    assert guard.check_paths(["nope.py"]) == 1
    assert "never measured" in ns["logger"].errors[0]


def test_the_guard_reads_configuration_live_not_at_construction(tmp_path):
    """A patch on the namespace after construction changes the verdict (the 'live namespace' contract)."""
    guard, ns = _guard(tmp_path)
    assert guard.verdict("f.py", MAX + 1) is not None
    ns["MAX_LINES"] = MAX + 1
    assert guard.verdict("f.py", MAX + 1) is None


def test_repin_reports_an_entry_it_cannot_rewrite_and_keeps_crlf(tmp_path):
    table = tmp_path / "table.py"
    table.write_bytes(b"KNOWN_LARGE = {\r\n    'q.py': 10,\r\n    \"a.py\": 10,\r\n}\r\n")
    guard, ns = _guard(tmp_path, known_large={"q.py": 10, "a.py": 10}, tracked=["q.py", "a.py"], table=table)
    _write(tmp_path, "q.py", 5)
    _write(tmp_path, "a.py", 6)
    guard.repin_ceilings()
    assert table.read_bytes() == b"KNOWN_LARGE = {\r\n    'q.py': 10,\r\n    \"a.py\": 6,\r\n}\r\n"
    assert any("q.py" in w for w in ns["logger"].warnings)


def test_export_binds_the_historical_module_surface(tmp_path):
    guard, ns = _guard(tmp_path)
    ns.clear()
    ns.update(MAX_LINES=MAX, KNOWN_LARGE={}, SELF_REL="s.py", EXCLUDED_PREFIXES=(), logger=_Log())
    guard.export()
    for name in ("verdict", "audit_ceilings", "run_audit", "check_paths", "repo_root", "count_lines", "normalise"):
        assert name in ns, name
    assert ns["verdict"] == guard.verdict
    assert ns["count_lines"] is core.count_lines


def test_run_plain_flags_anywhere_and_paths_as_given(tmp_path):
    guard, ns = _guard(tmp_path)
    ns["configure_logging"] = lambda _logger: None
    ns["run_audit"] = lambda: 7
    big, small = tmp_path / "big.py", tmp_path / "small.py"
    big.write_text("x\n" * (MAX + 1), encoding="utf-8")
    small.write_text("x\n" * MAX, encoding="utf-8")
    assert guard.run_plain([str(small), "--audit-ceilings"]) == 7
    assert guard.run_plain([str(small)]) == 0
    assert guard.run_plain([str(big)]) == 1
    assert guard.run_plain([str(tmp_path / "gone.py")]) == 1  # unreadable is a finding, not a skip


def test_run_configures_logging_before_dispatch(tmp_path):
    guard, ns = _guard(tmp_path)
    seen = []
    ns["configure_logging"] = seen.append
    assert guard.run([], "d", "a") == 0
    assert seen == [ns["logger"]]
