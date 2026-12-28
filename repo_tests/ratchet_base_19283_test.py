# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The down-only ratchets' base read: it catches a raise, and it refuses rather than guesses (#19283).

Hand-summed totals (MAX_CEILING_TOTAL, TOTAL_OCCURRENCES, css_rule_declarations) were the tripwire for a raised entry, and every PR that lowered any
entry edited the same total line, so two such PRs always conflicted. The tripwire is now the base
commit's own table (repo_tests/_ratchet_base.py). These tests pin its two promises: a raised or
added entry is reported, and a base it cannot read is an error, never "nothing rose".
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests._ratchet_base import (
    BaseHasNoTable,
    BaseUnavailable,
    added_entries,
    base_commit,
    base_file_present,
    base_table,
    base_text,
    literal_in,
    raised_entries,
    raised_known_entries,
)

from autobot_shared.isolated_git import git, make_repo


def test_a_raised_or_added_entry_is_reported_and_a_lowered_one_is_not() -> None:
    base = {"a.py": 700, "b.py": 650, "gone.py": 610}
    now = {"a.py": 701, "b.py": 640, "new.py": 900}
    assert raised_entries(now, base) == {"a.py": (700, 701), "new.py": (None, 900)}
    assert raised_entries({"a.py": 700}, base) == {}


def test_two_prs_lowering_different_entries_each_pass_against_the_same_base() -> None:
    """AC2: no shared line -- each PR's table is checked entry by entry against the base."""
    base = {"a.py": 700, "b.py": 650}
    assert raised_entries({"a.py": 690, "b.py": 650}, base) == {}
    assert raised_entries({"a.py": 700, "b.py": 640}, base) == {}
    assert raised_entries({"a.py": 690, "b.py": 640}, base) == {}


def _repo(tmp_path: Path, commits: int) -> Path:
    repo = make_repo(tmp_path / "repo")
    for n in range(commits):
        (repo / "table.py").write_text(f"KNOWN_LARGE = {{'x.py': {700 - n}}}\n", encoding="utf-8")
        git(repo, "add", "table.py")
        git(repo, "commit", "-q", "-m", f"c{n}")
    return repo


def test_in_ci_a_missing_head_parent_refuses_instead_of_passing(tmp_path, monkeypatch) -> None:
    """A depth-1 checkout has no HEAD^1: the ratchet must say so, never report 'nothing rose'."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")  # this suite itself runs inside a dispatched run (#20825)
    # CI itself may export the base (a push, or a PR into release, #19466); this test owns it
    monkeypatch.delenv("AUTOBOT_RATCHET_BASE_SHA", raising=False)
    with pytest.raises(BaseUnavailable, match="fetch-depth: 2"):
        base_commit(_repo(tmp_path, commits=1))


def test_in_ci_the_base_is_head_parent_and_reads_its_table(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    # CI itself may export the base (a push, or a PR into release, #19466); this test owns it
    monkeypatch.delenv("AUTOBOT_RATCHET_BASE_SHA", raising=False)
    repo = _repo(tmp_path, commits=2)
    assert literal_in(base_text(repo, "table.py"), "KNOWN_LARGE") == {"x.py": 700}
    assert base_text(repo, "not-there.py") is None


def test_a_sha_that_names_no_commit_refuses_rather_than_reading_as_an_absent_file(tmp_path) -> None:
    repo = _repo(tmp_path, 1)
    for missing in ("table.py", "not-there.py"):  # git 2.34 words both as "not in '000...0'" (#22742)
        with pytest.raises(BaseUnavailable, match="not a commit"):
            base_text(repo, missing, "0" * 40)


def test_locally_an_unresolvable_base_ref_refuses(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("AUTOBOT_RATCHET_BASE_REF", "origin/no-such-branch")
    with pytest.raises(BaseUnavailable, match="merge-base"):
        base_commit(_repo(tmp_path, commits=1))


def _history(tmp_path: Path, *tables: str, path: str = "table.py") -> tuple[Path, list[str]]:
    """A repo with one commit per table body (each written to *path*); returns (repo, shas)."""
    repo = make_repo(tmp_path / "hist")
    shas = []
    for body in tables:
        (repo / path).write_text(body, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "c")
        shas.append(git(repo, "rev-parse", "HEAD").stdout.strip())
    return repo, shas


def _ci(monkeypatch, *, base_sha: str = "") -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")  # not a dispatch: that refuses a missing base (#20825)
    monkeypatch.delenv("AUTOBOT_NIGHTLY", raising=False)  # a nightly's own env never reaches a fixture (#23643)
    # CI itself may export the base (a push, or a PR into release, #19466); this test owns it
    monkeypatch.delenv("AUTOBOT_RATCHET_BASE_SHA", raising=False)
    monkeypatch.setenv("AUTOBOT_RATCHET_BASE_SHA", base_sha)


def test_a_raise_its_pr_run_missed_turns_mains_landing_push_red(tmp_path, monkeypatch) -> None:
    """#19283 review: c1 raised 700 -> 720 and the PR run that spanned it was cancelled. Main's
    push run compares with `event.before` (c0, always an ancestor), so the landing push sees it,
    even when HEAD^1 (c1) already agrees with 720."""
    repo, shas = _history(tmp_path, "T = {'x.py': 700}\n", "T = {'x.py': 720}\n", "T = {'x.py': 720, 'y.py': 1}\n")
    _ci(monkeypatch)
    assert raised_entries({"x.py": 720}, base_table(repo, ("table.py",), "T")) == {}
    _ci(monkeypatch, base_sha=shas[0])
    assert raised_entries({"x.py": 720}, base_table(repo, ("table.py",), "T")) == {"x.py": (700, 720)}


def test_raising_both_mirrors_together_is_still_refused(tmp_path, monkeypatch) -> None:
    """The case a mirrored pair could not catch: hook and mirror raised in one commit."""
    repo, _ = _history(
        tmp_path,
        "KNOWN_LARGE = {'x.py': 700}\nMIRROR = {'x.py': 700}\n",
        "KNOWN_LARGE = {'x.py': 750}\nMIRROR = {'x.py': 750}\n",
    )
    _ci(monkeypatch)
    now = literal_in((repo / "table.py").read_text(encoding="utf-8"), "KNOWN_LARGE")
    assert raised_entries(now, base_table(repo, ("table.py",), "KNOWN_LARGE")) == {"x.py": (700, 750)}


def test_a_moved_table_is_read_from_its_old_path_at_the_base(tmp_path, monkeypatch) -> None:
    repo, _ = _history(tmp_path, "T = {'x.py': 700}\n")
    git(repo, "mv", "table.py", "moved.py")
    git(repo, "commit", "-q", "-m", "move")
    _ci(monkeypatch)
    assert base_table(repo, ("moved.py", "table.py"), "T") == {"x.py": 700}
    assert base_table(repo, ("moved.py",), "T") == {}, "without the old path every entry is an addition"


def test_an_event_base_sha_is_used_and_a_zero_one_is_ignored(tmp_path, monkeypatch) -> None:
    """merge_group.base_sha / push before: a 3-commit push is compared with its real base."""
    repo, shas = _history(tmp_path, "T = {'x.py': 700}\n", "T = {'x.py': 710}\n", "T = {'x.py': 720}\n")
    _ci(monkeypatch, base_sha=shas[0])
    assert base_commit(repo) == shas[0]
    _ci(monkeypatch, base_sha="0" * 40)
    assert base_commit(repo) == shas[1]


def test_an_unfetched_event_base_refuses(tmp_path, monkeypatch) -> None:
    repo, _ = _history(tmp_path, "T = {}\n", "T = {'x.py': 1}\n")
    _ci(monkeypatch, base_sha="1" * 40)
    with pytest.raises(BaseUnavailable, match="AUTOBOT_RATCHET_BASE_SHA"):
        base_commit(repo)


def test_no_later_run_can_cancel_a_stack_run():
    """#19283 review, restated for the landing stack (no CI runs on a push to main, owner rule 2026-12-09).

    The backstop for a raise a pull request's own run missed is the stack run, which diffs from the main commit the stack
    was cut from. A stack run has no pull request number, so its group is its own `stack/<ts>` ref and is never cancelled.
    """
    import yaml  # noqa: PLC0415

    ci = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    group = ci["concurrency"]["group"]
    assert "github.ref" in group and "push" not in group, f"a stack run keys on its own ref: {group!r}"
    assert ci["concurrency"]["cancel-in-progress"] == "${{ inputs.pr_number != '' }}"


def test_a_table_keyed_by_a_module_constant_reads_at_the_base() -> None:
    source = 'NAMED = "declarations"\nPINS = {NAMED: 24, "other": 2}\n'
    assert literal_in(source, "PINS") == {"declarations": 24, "other": 2}


def test_a_name_that_is_no_string_constant_is_still_refused() -> None:
    with pytest.raises(ValueError):
        literal_in("PINS = {UNKNOWN: 24}\n", "PINS")


def test_a_frozenset_table_reads_as_a_set() -> None:
    """#19704: an exemption list is a frozenset, and its base copy has to read as one."""
    source = 'ITEM = "a"\nEXEMPT = frozenset({ITEM, "b"})\n'
    assert literal_in(source, "EXEMPT") == frozenset({"a", "b"})


def test_an_emptied_frozenset_table_reads_as_the_empty_set() -> None:
    """#20382: once the exemption list drains, ``EXEMPT = frozenset()`` is still readable at the base."""
    assert literal_in("EXEMPT = frozenset()\n", "EXEMPT") == frozenset()


def test_added_entries_reports_only_additions_and_treats_a_missing_table_as_all_added() -> None:
    assert added_entries(frozenset({"a", "b"}), frozenset({"a", "c"})) == ["b"]
    assert added_entries(frozenset({"a"}), {}) == ["a"]


def test_a_base_without_the_table_is_its_own_error_and_reads_empty_only_on_request(tmp_path, monkeypatch) -> None:
    """#21573: 'the base has no such table' is a typed signal; callers never match its text."""
    repo, _ = _history(tmp_path, "OTHER = {'x.py': 1}\n", "OTHER = {'x.py': 1}\nT = {'x.py': 5}\n")
    _ci(monkeypatch)
    with pytest.raises(BaseHasNoTable, match="no literal T = "):
        base_table(repo, ("table.py",), "T")
    assert issubclass(BaseHasNoTable, BaseUnavailable), "a caller catching BaseUnavailable keeps working"
    assert base_table(repo, ("table.py",), "T", absent_as_empty=True) == {}
    assert raised_entries({"x.py": 5}, base_table(repo, ("table.py",), "T", absent_as_empty=True)) == {
        "x.py": (None, 5)
    }


def test_an_unresolvable_base_is_not_the_no_table_signal_even_when_empty_is_requested(tmp_path, monkeypatch) -> None:
    repo, _ = _history(tmp_path, "T = {'x.py': 1}\n")
    _ci(monkeypatch, base_sha="1" * 40)
    with pytest.raises(BaseUnavailable, match="AUTOBOT_RATCHET_BASE_SHA") as caught:
        base_table(repo, ("table.py",), "T", absent_as_empty=True)
    assert not isinstance(caught.value, BaseHasNoTable)


def test_a_base_without_the_file_still_reads_empty_and_a_present_table_is_unchanged(tmp_path, monkeypatch) -> None:
    repo, _ = _history(tmp_path, "T = {'x.py': 700}\n", "T = {'x.py': 700}\n# head\n")
    _ci(monkeypatch)
    assert base_table(repo, ("absent.py",), "T") == {}
    assert base_table(repo, ("absent.py",), "T", absent_as_empty=True) == {}
    assert base_table(repo, ("table.py",), "T", absent_as_empty=True) == {"x.py": 700}


def test_a_base_file_that_does_not_parse_still_raises_with_empty_requested(tmp_path, monkeypatch) -> None:
    repo, _ = _history(tmp_path, "T = {\n", "T = {\n# head\n")
    _ci(monkeypatch)
    with pytest.raises(SyntaxError):
        base_table(repo, ("table.py",), "T", absent_as_empty=True)


def test_the_base_file_being_absent_is_told_from_its_table_being_empty(tmp_path, monkeypatch) -> None:
    """#21573: only an absent file means the ratchet is new; an empty table is still compared."""
    repo, _ = _history(tmp_path, "E = {}\nT = {'x.py': 1}\n", "E = {}\nT = {'x.py': 1}\n# head\n")
    _ci(monkeypatch)
    assert not base_file_present(repo, ("absent.py",))
    assert base_file_present(repo, ("absent.py", "table.py")), "any of the paths counts"
    assert base_file_present(repo, ("table.py",)) and base_table(repo, ("table.py",), "E") == {}
    assert base_table(repo, ("table.py",), "T") == {"x.py": 1}
    assert raised_entries({"x.py": 1}, base_table(repo, ("table.py",), "E")) == {"x.py": (None, 1)}


def test_a_key_the_base_lacks_is_ignored_and_only_a_known_key_that_rose_is_reported() -> None:
    base = {"rose": 1, "fell": 5, "same": 3}
    now = {"rose": 2, "fell": 4, "same": 3, "new": 9}
    assert raised_known_entries(now, base) == {"rose": (1, 2)}
    assert raised_known_entries({"new": 9}, base) == {}
    assert raised_known_entries(now, {}) == {}, "an empty base has no key that could have risen"
    assert raised_entries({"new": 9}, base) == {"new": (None, 9)}, "the strict comparison still refuses it"


def test_a_dispatched_run_without_a_base_refuses_and_with_one_uses_it(tmp_path, monkeypatch) -> None:
    """#20825: a dispatch tests a branch head, so HEAD^1 is the previous commit of the branch, not its base."""
    repo, shas = _history(tmp_path, "T = {'x.py': 700}\n", "T = {'x.py': 710}\n", "T = {'x.py': 720}\n")
    _ci(monkeypatch, base_sha="")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    with pytest.raises(BaseUnavailable, match="workflow_dispatch"):
        base_commit(repo)
    monkeypatch.setenv("AUTOBOT_RATCHET_BASE_SHA", shas[0])
    assert base_commit(repo) == shas[0]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("AUTOBOT_RATCHET_BASE_SHA", "")
    assert base_commit(repo) == shas[1], "control: the same environment on a push still reads HEAD^1"


def test_a_dispatched_nightly_of_main_reads_main_before_its_last_merge(tmp_path, monkeypatch) -> None:
    """#23643: a nightly tests main's tip, so HEAD^1 is its base; the same dispatch of any other ref still refuses."""
    repo, shas = _history(tmp_path, "T = {'x.py': 700}\n", "T = {'x.py': 710}\n", "T = {'x.py': 720}\n")
    _ci(monkeypatch, base_sha="")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("AUTOBOT_NIGHTLY", "true")
    assert base_commit(repo) == shas[1]
    monkeypatch.setenv("GITHUB_REF", "refs/heads/stack/20261224-2039")
    with pytest.raises(BaseUnavailable, match="workflow_dispatch"):
        base_commit(repo)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("AUTOBOT_NIGHTLY", "false")
    with pytest.raises(BaseUnavailable, match="workflow_dispatch"):
        base_commit(repo)
