# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""scripts/repin_reach_floors.py rewrites exactly the stale floor it measured, and nothing else (#19282).

Re-pinning was a hand edit per floor, every train. The script measures each declaration and
rewrites its literal ``floor=`` mid-window; these tests pin the rewrite itself on fixture source:
the right call, the right line, the standard comment, an expression floor left for a human.
"""

from __future__ import annotations

import ast
import importlib.util
import re

import pytest
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, make_repo
from tools.lint import _parse_cache as parse_cache

_SPEC = importlib.util.spec_from_file_location("repin_reach_floors", repo_root() / "scripts" / "repin_reach_floors.py")
repin = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(repin)

_SOURCE = """\
OTHER = declare(
    "other-scan",
    discover=_d,
    floor=10,  # untouched
    growth=4,
)
REACH = declare(
    "the-scan",
    discover=_d,
    floor=100,  # mid-window: population 110, window (90, 110)
    growth=20,
)
"""


def test_the_named_declarations_literal_floor_is_rewritten_mid_window() -> None:
    new, status = repin.repin_source(_SOURCE, "the-scan", mid=140, count=150, low=130, high=150)
    assert status == "re-pinned"
    assert "    floor=140,  # mid-window: population 150, window (130, 150)\n" in new
    assert "    floor=10,  # untouched\n" in new, "another declaration's floor was touched"
    assert new.count("floor=") == 2


def _with_comment(comment: str) -> str:
    return _SOURCE.replace("# mid-window: population 110, window (90, 110)", comment)


def test_a_note_after_the_measurement_survives_the_refresh() -> None:
    """#22197: notes follow the measurement after "; " -- only the measurement is refreshed."""
    source = _with_comment("# mid-window: population 110, growth 20 (2026-11-23); pins until it lands (#19676)")
    new, status = repin.repin_source(source, "the-scan", mid=140, count=150, low=130, high=150)
    assert status == "re-pinned"
    expected = "floor=140,  # mid-window: population 150, window (130, 150); pins until it lands (#19676)\n"
    assert expected in new


def test_a_mid_window_marker_inside_the_note_is_left_untouched() -> None:
    """#22197: only the first measurement is refreshed; a later ``# mid-window:`` in the note stays as written."""
    note = "; see the old # mid-window: population 99, window (1, 2) (#19676)"
    source = _with_comment("# mid-window: population 110, growth 20 (2026-11-23)" + note)
    new, status = repin.repin_source(source, "the-scan", mid=140, count=150, low=130, high=150)
    assert status == "re-pinned"
    assert "floor=140,  # mid-window: population 150, window (130, 150)" + note + "\n" in new


def test_a_comment_without_a_note_gains_none() -> None:
    new, _ = repin.repin_source(_SOURCE, "the-scan", mid=140, count=150, low=130, high=150)
    assert "floor=140,  # mid-window: population 150, window (130, 150)\n" in new and ";" not in new


def test_an_expression_floor_is_left_for_a_human() -> None:
    source = 'R = declare(\n    "x",\n    discover=_d,\n    floor=_FLOOR,\n    growth=4,\n)\n'
    new, status = repin.repin_source(source, "x", mid=5, count=9, low=1, high=9)
    assert new == source and "not a literal integer" in status


def test_a_missing_declaration_is_reported_not_guessed() -> None:
    new, status = repin.repin_source(_SOURCE, "no-such-scan", mid=1, count=1, low=1, high=1)
    assert new == _SOURCE and status == "declare() call not found"


# Split so the reach sweep's declare-call grep (reach_declarations_test) does not read
# this planted source as a production declaration it never imported.
_ONE_LINE_CALL = "R = decl" + "are"


def test_one_line_calls_underscored_and_spaced_floors_are_found() -> None:
    """27's review: located through the AST, not text, so each layout works."""
    for source in (
        _ONE_LINE_CALL + '("x", discover=_d, floor=1_000, growth=40)\n',
        _ONE_LINE_CALL + '("x", discover=_d, floor = 1000, growth=40)\n',
        'R = declare(\n    "x", discover=_d,\n    floor=1000)\n',
    ):
        new, status = repin.repin_source(source, "x", mid=1020, count=1040, low=1000, high=1040)
        assert status == "re-pinned", source
        assert "1020" in new and "1000," not in new.replace("(1000, 1040)", ""), new


def test_non_ascii_before_the_floor_and_a_form_feed_line_break_are_handled() -> None:
    """CodeRabbit on #19364: ast columns are UTF-8 bytes, and str.splitlines breaks on \\f where ast does not."""
    source = "# \x0c\n" + _ONE_LINE_CALL + '("x", what="déjà vu", floor=1000, growth=40)\n'
    new, status = repin.repin_source(source, "x", mid=1020, count=1040, low=1000, high=1040)
    assert status == "re-pinned"
    assert new.startswith("# \x0c\n" + _ONE_LINE_CALL + '("x", what="déjà vu", floor=1020, growth=40)'), new
    parse_cache.parse(new)


def test_a_hand_written_comment_is_kept_and_a_mid_window_one_refreshed() -> None:
    kept, _ = repin.repin_source(
        'R = declare(\n    "x",\n    floor=50,  # see #123 for why\n)\n', "x", mid=60, count=70, low=50, high=70
    )
    assert "    floor=60,  # see #123 for why\n" in kept


class _Reach:
    """A stand-in declaration for main()'s exit codes."""

    def __init__(self, name: str, stale: bool) -> None:
        self.name, self.min_fraction, self._stale = name, None, stale

    def staleness(self, root):
        return f"[{self.name}] floor is stale" if self._stale else None


def _main(monkeypatch, declarations, failures, *argv) -> int:
    monkeypatch.setattr(repin, "_declarations", lambda: (declarations, failures))
    monkeypatch.setattr(repin, "_repin", lambda r: f"PIN   {r.name}")
    monkeypatch.setattr(repin, "_unpin_all", lambda _declarations: set())
    return repin.main(list(argv))


def test_main_exit_codes(monkeypatch, capsys) -> None:
    assert _main(monkeypatch, [_Reach("a", False)], {}, "--check") == 0
    assert _main(monkeypatch, [_Reach("a", True)], {}, "--check") == 1
    assert _main(monkeypatch, [_Reach("a", True)], {}) == 0, "write mode re-pinned everything stale"


def test_an_import_failure_is_never_a_clean_result(monkeypatch, capsys) -> None:
    """27's review: a guard that could not import was not measured -- exit 2, in both modes."""
    for argv in (("--check",), ()):
        assert _main(monkeypatch, [_Reach("a", False)], {"broken_test": "ImportError: x"}, *argv) == 2
    assert "No stale reach floors." not in capsys.readouterr().out


def test_ci_enforces_staleness_on_merge_trains() -> None:
    """The one place staleness fails must stay wired: the reach-running job calls the shared scope entry.

    #22147 moved the train-*/merge-group/main rule out of the step's ``if:`` into
    ``pipeline-scripts/reach_audit_scope.py``; the step must run it
    unconditionally, and the entry must still turn the audit on for a train-* head.
    """
    import yaml
    from repo_tests._reach import REACH_AUDIT_ENV

    steps = yaml.safe_load((repo_root() / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"][
        "python-shard"
    ]["steps"]
    wired = [s for s in steps if "pipeline-scripts/reach_audit_scope.py" in str(s.get("run", ""))]
    assert wired, "ci.yml's python-shard job no longer runs pipeline-scripts/reach_audit_scope.py (#22147)"
    assert not any("if" in s for s in wired), "the scope rule lives in the script; the step must not re-gate it"
    spec = importlib.util.spec_from_file_location(
        "reach_audit_scope", repo_root() / "pipeline-scripts" / "reach_audit_scope.py"
    )
    scope = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scope)
    assert scope.REACH_AUDIT_ENV == REACH_AUDIT_ENV
    assert scope.audit_applies("pull_request", "train-100", ""), "train-* heads no longer get the audit"


# ---------------------------------------- #20050: a floor stale on the base, a branch that did not cause it


def _base_stale(monkeypatch, tmp_path, changed, *extra):
    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    guard.write_text("", encoding="utf-8")
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    monkeypatch.setattr(repin, "_changed_files", lambda _ref, _head="HEAD": changed)
    return _main(monkeypatch, [_Reach("a", True)], {}, "--check", "--changed-since", "origin/main", *extra)


def test_a_floor_stale_from_the_base_does_not_fail_a_branch_that_left_it_alone(monkeypatch, tmp_path, capsys) -> None:
    assert _base_stale(monkeypatch, tmp_path, {"docs/x.md"}) == 0
    assert capsys.readouterr().out.startswith("BASE-STALE a:")


def test_a_branch_that_touched_the_guard_still_answers_for_its_floor(monkeypatch, tmp_path, capsys) -> None:
    assert _base_stale(monkeypatch, tmp_path, {"repo_tests/g_test.py"}) == 1
    assert capsys.readouterr().out.startswith("STALE a:")


def test_when_git_cannot_say_what_changed_the_floor_still_blocks(monkeypatch, tmp_path, capsys) -> None:
    assert _base_stale(monkeypatch, tmp_path, None) == 1
    assert capsys.readouterr().out.startswith("STALE a:")


def test_changed_only_never_measures_a_guard_the_push_left_alone(monkeypatch, tmp_path, capsys) -> None:
    """#21329: the pre-push form filters declarations BEFORE staleness, so an untouched guard prints nothing."""
    assert _base_stale(monkeypatch, tmp_path, {"docs/x.md"}, "--changed-only") == 0
    out = capsys.readouterr().out
    assert "STALE" not in out and "No stale reach floors." in out


def test_changed_only_still_judges_a_guard_the_push_changed(monkeypatch, tmp_path, capsys) -> None:
    assert _base_stale(monkeypatch, tmp_path, {"repo_tests/g_test.py"}, "--changed-only") == 1
    assert capsys.readouterr().out.startswith("STALE a:")


def test_changed_only_keeps_every_guard_when_git_cannot_say(monkeypatch, tmp_path, capsys) -> None:
    assert _base_stale(monkeypatch, tmp_path, None, "--changed-only") == 1
    assert capsys.readouterr().out.startswith("STALE a:")


def test_changed_only_needs_a_range(monkeypatch) -> None:
    with pytest.raises(SystemExit):
        _main(monkeypatch, [], {}, "--check", "--changed-only")


def test_changed_files_diffs_the_head_it_is_given(monkeypatch, tmp_path) -> None:
    make_repo(tmp_path, default_branch="main")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-qm", "one")
    git(tmp_path, "switch", "-qc", "branch")
    (tmp_path / "mine.txt").write_text("b", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-qm", "two")
    git(tmp_path, "switch", "-q", "main")  # HEAD is main; the pushed sha is the branch tip
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    assert repin._changed_files("main", "branch") == {"mine.txt"}
    assert repin._changed_files("main") == set()


def test_without_the_option_every_stale_floor_still_fails(monkeypatch, capsys) -> None:
    assert _main(monkeypatch, [_Reach("a", True)], {}, "--check") == 1
    assert capsys.readouterr().out.startswith("STALE a:")


def test_changed_files_reads_the_branchs_own_diff_from_real_git(monkeypatch, tmp_path) -> None:
    make_repo(tmp_path, default_branch="main")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-qm", "one")
    git(tmp_path, "switch", "-qc", "branch")
    (tmp_path / "mine.txt").write_text("b", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-qm", "two")
    git(tmp_path, "switch", "-q", "main")
    (tmp_path / "main_only.txt").write_text("c", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-qm", "three")
    git(tmp_path, "switch", "-q", "branch")
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    assert repin._changed_files("main") == {"mine.txt"}
    assert repin._changed_files("no-such-ref") is None


def test_an_import_failure_names_its_reason(monkeypatch, capsys) -> None:
    _main(monkeypatch, [], {"g": "Traceback\nModuleNotFoundError: No module named 'x'"}, "--check")
    err = capsys.readouterr().err
    assert "g: ModuleNotFoundError: No module named 'x'" in err and "train audit" in err


def _diff(*lines: str) -> str:
    return "\n".join(("--- a/x", "+++ b/x", "@@ -1 +1 @@", *lines))


def test_a_floor_only_change_doesnt_make_a_guard_the_branchs_19673() -> None:
    from scripts.repin_reach_floors import only_floor_lines

    assert only_floor_lines(_diff("-    floor=10,  # mid-window: population 20", "+    floor=12,"))
    assert not only_floor_lines(_diff("-    floor=10,", "+    floor=12,", "+    growth=9,")), "a real change counts"
    assert not only_floor_lines(_diff("+def discover(): ...")), "a real change counts"
    assert not only_floor_lines(""), "no change isn't a floor-only change"


# ---------------------------------------- #22110: the PIN line names the line it rewrote


def test_the_pin_line_carries_the_line_of_the_floor_it_rewrote(monkeypatch, tmp_path) -> None:
    """A declaration spanning several lines, and the new value written earlier in the file too."""
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    guard.write_text(
        "OTHER = 130\nX = declare(\n    'multi',\n    discover=_d,\n    what='x',\n    floor=100,\n    growth=40,\n)\n",
        encoding="utf-8",
    )
    reach = Reach(name="multi", discover=lambda _r: list(range(150)), pinned_floor=100, what="x", growth=40)
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    line = repin._repin(reach)
    assert line == "PIN   multi: floor -> 130 (population 150) in repo_tests/g_test.py:6", line
    assert guard.read_text(encoding="utf-8").splitlines()[5].startswith("    floor=130,")


def test_a_pin_the_base_can_compute_is_removed_not_re_pinned_19676() -> None:
    new, status = repin.unpin_source(_SOURCE, "the-scan")
    assert status == "unpinned"
    assert "floor=100" not in new and "    floor=10,  # untouched\n" in new
    assert new.count("floor=") == 1 and "    growth=20,\n)" in new


def test_an_expression_floor_or_a_shared_line_is_left_for_a_human_19676() -> None:
    _, status = repin.unpin_source(_SOURCE.replace("floor=100,", "floor=_FLOOR,"), "the-scan")
    assert status.startswith("floor is not a literal integer")
    shared = 'X = declare(\n"one", discover=_d, floor=5, what="x")\n'
    _, status = repin.unpin_source(shared, "one")
    assert status.startswith("floor= shares its line")


def test_unpin_keeps_a_pin_the_base_cannot_compute_19676(monkeypatch) -> None:
    from repo_tests import _reach_base
    from repo_tests._ratchet_base import BaseUnavailable
    from repo_tests._reach import Reach

    def refuse(_reach):
        raise BaseUnavailable("new in this commit")

    reach = Reach(name="new-guard", discover=lambda _r: [], pinned_floor=9, what="x", growth=2)
    monkeypatch.setattr(_reach_base, "base_population", refuse)
    assert repin._unpin(reach) is None, "a guard new in this commit stays pinned until it lands"
    monkeypatch.setitem(_reach_base.PINNED_BY_DESIGN, "new-guard", "fixed")
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 50)
    assert repin._unpin(reach) is None, "a guard pinned by design keeps its pin"


def test_unpin_keeps_a_pin_whose_computed_floor_is_zero_or_less_19676(monkeypatch, tmp_path) -> None:
    """base 3 - skips 0 - growth 3 = 0: the source is found and unpinnable, yet the pin is kept; a computed floor of zero
    or less never unpins. The second half is the equal-to-pin boundary: base 12 computes 9, the pin, so it unpins."""
    from repo_tests import _reach_base
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    text = "X = declare(\n    'new-guard',\n    what='x',\n    floor=9,\n    growth=3,\n)\n"
    guard.write_text(text, encoding="utf-8")
    reach = Reach(name="new-guard", discover=lambda _r: [], pinned_floor=9, what="x", growth=3)
    found = []
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda r: found.append(r.name) or guard)
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 3)
    assert reach.skips == 0 and 3 - reach.skips - reach.growth == 0
    assert repin._unpin(reach) is None, "a computed floor of zero keeps the pin"
    assert found == [
        "new-guard"
    ], "the source was found, yet the pin was kept: a computed floor of zero or less never unpins"
    assert guard.read_text(encoding="utf-8") == text
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 12)
    assert repin._unpin(reach).startswith("UNPIN new-guard"), "a computed floor of 9 reaches the pin of 9"
    assert "floor=" not in guard.read_text(encoding="utf-8")


def test_unpin_keeps_a_pin_above_the_computed_floor_and_unpins_at_or_above_it_23582(monkeypatch, tmp_path) -> None:
    from repo_tests import _reach_base
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    text = "X = declare(\n    'p',\n    what='x',\n    floor=34,\n    growth=20,\n)\n"
    guard.write_text(text, encoding="utf-8")
    reach = Reach(name="p", discover=lambda _r: [], pinned_floor=34, what="x", growth=20)
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 34)  # computed 14 < pin 34
    assert repin._unpin(reach) is None, "unpinning would lower the floor from 34 to 14"
    assert guard.read_text(encoding="utf-8") == text
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 54)  # computed 34 == pin
    assert repin._unpin(reach).startswith("UNPIN p"), "a computed floor equal to the pin unpins"
    guard.write_text(text, encoding="utf-8")
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 60)  # computed 40 > pin
    assert repin._unpin(reach).startswith("UNPIN p"), "a computed floor above the pin unpins"
    assert "floor=" not in guard.read_text(encoding="utf-8")


def test_check_without_unpin_leaves_pins_alone_19676(monkeypatch) -> None:
    from repo_tests._reach import Reach

    reach = Reach(name="pinned", discover=lambda _r: [], pinned_floor=9, what="x", growth=3)
    monkeypatch.setattr(repin, "_unpin", lambda _r: pytest.fail("a check must not unpin"))
    monkeypatch.setattr(Reach, "staleness", lambda _self, _root: None)
    assert repin._stale_floors([reach], unpin=False) == []


def test_unpin_names_the_line_and_removes_the_literal_19676(monkeypatch, tmp_path) -> None:
    from repo_tests import _reach_base
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    guard.write_text("X = declare(\n    'one',\n    what='x',\n    floor=100,\n    growth=40,\n)\n", encoding="utf-8")
    reach = Reach(name="one", discover=lambda _r: [], pinned_floor=100, what="x", growth=40)
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 150)
    line = repin._unpin(reach)
    assert line == "UNPIN one: floor=100 removed, computed from the base in repo_tests/g_test.py:4", line
    assert "floor=" not in guard.read_text(encoding="utf-8")


_NAMED = """\
#: the sweep reaches this many files
_FLOOR = 100  # mid-window: population 110, window (90, 110)
OTHER = 7
REACH = declare(
    "the-scan",
    discover=_d,
    floor=_FLOOR,
    growth=20,
)
"""


def test_a_name_form_floor_is_re_pinned_by_editing_its_constant_22806() -> None:
    new, status = repin.repin_source(_NAMED, "the-scan", mid=140, count=150, low=130, high=150)
    assert status == "re-pinned"
    assert "_FLOOR = 140  # mid-window: population 150, window (130, 150)\n" in new
    assert "    floor=_FLOOR,\n" in new and "OTHER = 7\n" in new


def test_a_name_form_floor_the_base_computes_is_unpinned_with_its_constant_22806() -> None:
    new, status = repin.unpin_source(_NAMED, "the-scan")
    assert status == "unpinned"
    assert "floor=" not in new and "_FLOOR" not in new and "the sweep reaches" not in new
    assert "OTHER = 7\n" in new and "    growth=20,\n" in new


def test_an_unpinned_constant_is_kept_while_other_code_reads_it_22806() -> None:
    read = _NAMED + "\n\ndef test_x(n):\n    assert n >= _FLOOR\n"
    for keep, source in ((False, read), (True, _NAMED)):
        new, status = repin.unpin_source(source, "the-scan", keep_constant=keep)
        assert status == "unpinned" and "floor=_FLOOR" not in new
        assert "_FLOOR = 100" in new


def test_a_constant_sharing_its_line_is_kept_22806() -> None:
    source = _NAMED.replace("_FLOOR = 100  # mid-window: population 110, window (90, 110)", "_FLOOR = 100; B = 2")
    new, status = repin.unpin_source(source, "the-scan")
    assert status.startswith("unpinned (NOTE:") and "_FLOOR" in status
    assert "floor=" not in new and "_FLOOR = 100; B = 2\n" in new and "OTHER = 7\n" in new


@pytest.mark.parametrize(
    "source",
    [_NAMED + "_FLOOR = 5\n", _NAMED.replace("_FLOOR = 100", "_FLOOR = 50 * 2")],
    ids=["bound twice", "computed"],
)
def test_an_ambiguous_constant_is_a_note_not_a_rewrite_22806(source: str) -> None:
    for new, status in (
        repin.repin_source(source, "the-scan", mid=1, count=2, low=0, high=3),
        repin.unpin_source(source, "the-scan"),
    ):
        assert new == source and status.startswith("floor is not a literal integer"), status


def test_a_constant_shared_by_two_declarations_is_not_re_pinned_22806() -> None:
    source = _NAMED + "B = decl" + "are('other', discover=_d, floor=_FLOOR)\n"
    new, status = repin.repin_source(source, "the-scan", mid=1, count=2, low=0, high=3)
    assert new == source and "several declarations" in status


def test_an_unpin_note_never_fails_the_run_22806(monkeypatch, tmp_path) -> None:
    from repo_tests import _reach_base
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    guard.write_text(_NAMED.replace("_FLOOR = 100", "_FLOOR = 50 * 2"), encoding="utf-8")
    reach = Reach(name="the-scan", discover=lambda _r: [], pinned_floor=100, what="x", growth=20)
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 150)
    line = repin._unpin(reach)
    assert line.startswith("NOTE  the-scan: floor is not a literal integer"), line


def test_only_a_floor_still_stale_prints_a_stale_line_22806(monkeypatch, capsys) -> None:
    monkeypatch.setattr(repin, "_declarations", lambda: ([_Reach("fixed", True), _Reach("fine", False)], {}))
    monkeypatch.setattr(repin, "_unpin_all", lambda _declarations: set())
    monkeypatch.setattr(repin, "_repin", lambda r: f"SKIP  {r.name}: an equality pin (g_test.py)")
    assert repin.main([]) == 1
    out = capsys.readouterr().out.splitlines()
    expected = ["STALE fixed: [fixed] floor is stale -- an equality pin (g_test.py)"]
    assert [ln for ln in out if ln.startswith("STALE")] == expected
    monkeypatch.setattr(repin, "_declarations", lambda: ([_Reach("fine", False)], {}))
    assert repin.main([]) == 0
    assert "STALE" not in capsys.readouterr().out


def test_the_workflow_fails_only_on_stale_lines_22806() -> None:
    text = (repo_root() / ".github" / "workflows" / "repin-reach-floors.yml").read_text(encoding="utf-8")
    assert "grep '^STALE ' repin.log" in text and "grep '^SKIP' repin.log" not in text


def test_owns_its_lines_is_true_alone_and_false_when_a_statement_shares_the_line_22806() -> None:
    alone = parse_cache.parse("X = 1\nY = 2\n").body[0]
    assert repin._owns_its_lines("X = 1\nY = 2\n", alone)
    shared = parse_cache.parse("X = 1; Y = 2\n").body[0]
    assert not repin._owns_its_lines("X = 1; Y = 2\n", shared)


def test_an_unused_line_owning_constant_is_removed_without_a_note_22806() -> None:
    new, note = repin._drop_unused_constant("#: why\n_FLOOR = 100\nOTHER = 7\n", "_FLOOR")
    assert note == "" and new == "OTHER = 7\n"


def test_the_unpin_line_keeps_path_line_last_when_the_constant_stays_22806(monkeypatch, tmp_path) -> None:
    from repo_tests import _reach_base
    from repo_tests._reach import Reach

    guard = tmp_path / "repo_tests" / "g_test.py"
    guard.parent.mkdir()
    guard.write_text("_F = 100; _G = 1\nX = declare(\n    'one',\n    floor=_F,\n    growth=40,\n)\n", encoding="utf-8")
    reach = Reach(name="one", discover=lambda _r: [], pinned_floor=100, what="x", growth=40)
    monkeypatch.setattr(repin, "_ROOT", tmp_path)
    monkeypatch.setattr(repin, "_source_file", lambda _r: guard)
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 150)
    line = repin._unpin(reach)
    assert "(NOTE: " in line and re.search(r" in repo_tests/g_test\.py:4$", line), line


def _population_comments(source: str) -> list[str]:
    """Names of declared floors whose line comment states a population outside the mid-window stamp (#22108)."""
    calls = [n for n in ast.walk(parse_cache.parse(source)) if repin._is_declare(n) and n.args]
    names = [c.args[0].value for c in calls if isinstance(c.args[0], ast.Constant)]
    found = []
    for name in names:
        node, _why = repin._int_literal(source, name)
        if node is None:
            continue
        tail = source.encode("utf-8").splitlines()[node.lineno - 1][node.end_col_offset :].decode("utf-8")
        comment = tail[tail.find("#") :] if "#" in tail else ""
        if comment and "mid-window:" not in comment and repin.states_population(comment):
            found.append(name)
    return found


def test_no_floor_comment_states_a_population_outside_the_stamp_22108() -> None:
    offenders = {
        path.name: bad
        for path in sorted((repo_root() / "repo_tests").glob("*.py"))
        if (bad := _population_comments(path.read_text(encoding="utf-8")))
    }
    assert not offenders, f"a free-form floor comment states a population; use the mid-window stamp: {offenders}"


def test_the_guard_flags_a_free_form_population_and_passes_the_stamp_22108() -> None:
    stamped = _SOURCE
    free_form = _with_comment("# measured 1525")
    assert _population_comments(free_form) == ["the-scan"]
    assert _population_comments(stamped) == []
    assert _population_comments(_with_comment("# see #123, 2026-12-14")) == []


def test_a_repin_leaves_no_comment_stating_the_old_population_22108() -> None:
    """Contrast pair: the free-form comment loses its old number; the one that states none is kept."""
    stale, _ = repin.repin_source(_with_comment("# measured 1525"), "the-scan", mid=140, count=150, low=130, high=150)
    assert "    floor=140,  # mid-window: population 150, window (130, 150)\n" in stale
    assert "1525" not in stale
    kept, _ = repin.repin_source(_with_comment("# see #123 for why"), "the-scan", mid=140, count=150, low=130, high=150)
    assert "    floor=140,  # see #123 for why\n" in kept
