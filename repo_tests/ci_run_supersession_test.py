# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Precision of the CI supersession selector's group key (#18036, #13439).

The selector decides which queued runs are "superseded predecessors", and that
verdict turns the runner-health probe red. Each case below pins one true or
false positive so a future key change cannot reintroduce either.
"""

import importlib.util
from datetime import datetime, timedelta, timezone

import pytest
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "pipeline-scripts" / "ci_run_supersession.py"
NOW = datetime(2026, 8, 2, 12, 0, 0, tzinfo=timezone.utc)
REPO = "mrveiss/AutoBot-AI"
WITH_GROUP = ".github/workflows/ci.yml"
NO_GROUP = ".github/workflows/_gate-codeql.yml"


@pytest.fixture(scope="module")
def sup():
    spec = importlib.util.spec_from_file_location("ci_run_supersession", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(number, minutes_ago, pr=None, **overrides):
    run = {
        "id": 1000 + number,
        "run_number": number,
        "workflow_id": 77,
        "head_branch": "feature",
        "event": "pull_request",
        "status": "queued",
        "path": WITH_GROUP,
        "created_at": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_repository": {"full_name": REPO},
        "pull_requests": [{"number": pr}] if pr is not None else [],
    }
    run.update(overrides)
    return run


def _select(sup, runs, paths=None):
    return sup.superseded_stuck_runs(runs, NOW, REPO, 5, 100, paths)


def test_two_pull_requests_on_one_head_branch_do_not_supersede_each_other(sup):
    older, newer = _run(1, 60, pr=10), _run(2, 30, pr=11)

    assert sup.concurrency_group_key(older) != sup.concurrency_group_key(newer)
    assert _select(sup, [older, newer]) == []


def test_the_same_pull_request_re_pushed_is_one_group(sup):
    older, newer = _run(1, 60, pr=10), _run(2, 30, pr=10)

    assert sup.concurrency_group_key(older) == sup.concurrency_group_key(newer)
    assert [r["run_number"] for r in _select(sup, [older, newer])] == [1]


def test_a_pull_request_run_is_keyed_on_its_merge_ref(sup):
    assert sup.concurrency_group_key(_run(1, 5, pr=42))[1] == "refs/pull/42/merge"


def test_a_pull_request_run_without_a_number_falls_back_to_the_branch(sup):
    assert sup.concurrency_group_key(_run(1, 5))[1] == "feature"


def test_push_runs_still_group_by_branch(sup):
    older = _run(1, 60, event="push", head_branch="main")
    newer = _run(2, 30, event="push", head_branch="main")

    assert [r["run_number"] for r in _select(sup, [older, newer])] == [1]


def test_a_push_run_and_a_pull_request_run_on_one_branch_stay_apart(sup):
    push = _run(1, 60, event="push")
    pull = _run(2, 30, pr=10)

    assert _select(sup, [push, pull]) == []


def test_runs_of_a_workflow_without_concurrency_are_excluded(sup):
    older, newer = _run(1, 60, pr=10, path=NO_GROUP), _run(2, 30, pr=10, path=NO_GROUP)

    assert _select(sup, [older, newer], {WITH_GROUP}) == []


def test_runs_of_a_workflow_with_concurrency_are_still_selected(sup):
    older, newer = _run(1, 60, pr=10), _run(2, 30, pr=10)

    assert [r["run_number"] for r in _select(sup, [older, newer], {WITH_GROUP})] == [1]


def test_an_unknown_workflow_set_does_not_filter(sup):
    """None means the directory was unreadable: absence cannot be shown."""
    older, newer = _run(1, 60, pr=10, path=NO_GROUP), _run(2, 30, pr=10, path=NO_GROUP)

    assert len(_select(sup, [older, newer], None)) == 1


def test_only_a_top_level_concurrency_key_counts(sup):
    assert sup.declares_workflow_concurrency("name: x\nconcurrency:\n  group: g\njobs: {}\n")
    assert not sup.declares_workflow_concurrency("name: x\njobs:\n  a:\n    concurrency: g\n")
    assert not sup.declares_workflow_concurrency("# concurrency: g\nname: x\n")


def test_the_workflow_directory_is_classified_by_declared_concurrency(sup, tmp_path):
    (tmp_path / "with.yml").write_text("concurrency:\n  group: g\n", encoding="utf-8")
    (tmp_path / "without.yml").write_text("name: x\n", encoding="utf-8")

    assert sup.concurrency_workflow_paths(str(tmp_path)) == {(tmp_path / "with.yml").as_posix()}
    assert sup.concurrency_workflow_paths(str(tmp_path / "missing")) is None


def test_the_shared_loader_filters_by_predicate_and_suffix(sup, tmp_path):
    (tmp_path / "a.yml").write_text("hit\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text("miss\n", encoding="utf-8")
    (tmp_path / "c.txt").write_text("hit\n", encoding="utf-8")

    def has_hit(text):
        return "hit" in text

    assert sup.workflow_paths_matching(str(tmp_path / "missing"), has_hit) is None
    assert sup.workflow_paths_matching(str(tmp_path), has_hit) == {(tmp_path / "a.yml").as_posix()}


def test_the_reported_count_is_the_count_found_not_the_print_cap(sup):
    found = [_run(n, 100 - n, pr=10) for n in range(1, 6)]
    lines = sup.superseded_report_lines(found, 9, REPO, NOW, 5, lambda r: "u", reported_cap=2)

    assert "5 stuck predecessor(s)" in lines[0]
    assert any("and 3 more" in line for line in lines)


# #22946: a group keyed on the commit is one group per commit, so an older queued run is not its predecessor.
CI_PUSH_GROUP = "  group: ${{ github.workflow }}-${{ (github.event_name == 'push' && github.sha || github.ref) }}\n"
ALL_EVENTS_SHA_GROUP = "  group: ${{ github.workflow }}-${{ github.event_name }}-${{ github.sha }}\n"
REF_GROUP = "  group: ${{ github.workflow }}-${{ github.ref }}\n"


def _per_commit(sup, group_line):
    return sup.per_commit_group_events(
        f"on: push\n\nconcurrency:\n  # a comment\n{group_line}  cancel-in-progress: true\n\njobs: {{}}\n"
    )


def test_a_group_naming_the_sha_only_for_a_push_is_per_commit_for_push_alone(sup):
    assert _per_commit(sup, CI_PUSH_GROUP) == frozenset({"push"})


def test_a_group_naming_the_sha_for_every_event_is_per_commit_for_every_event(sup):
    assert _per_commit(sup, ALL_EVENTS_SHA_GROUP) is None


def test_a_ref_keyed_group_is_not_per_commit(sup):
    assert _per_commit(sup, REF_GROUP) == frozenset()


def _paths(sup, per_commit):
    return sup.ConcurrencyPaths({WITH_GROUP}, per_commit)


def test_push_runs_of_a_commit_keyed_workflow_do_not_supersede_each_other(sup):
    older = _run(1, 60, event="push", head_branch="main", head_sha="a" * 40)
    newer = _run(2, 30, event="push", head_branch="main", head_sha="b" * 40)

    assert _select(sup, [older, newer], _paths(sup, {WITH_GROUP: frozenset({"push"})})) == []


def test_two_runs_of_the_same_commit_in_a_commit_keyed_workflow_still_supersede(sup):
    older = _run(1, 60, event="push", head_branch="main", head_sha="a" * 40)
    newer = _run(2, 30, event="push", head_branch="main", head_sha="a" * 40)

    selected = _select(sup, [older, newer], _paths(sup, {WITH_GROUP: frozenset({"push"})}))
    assert [r["run_number"] for r in selected] == [1]


def test_a_dispatch_run_of_a_push_only_commit_keyed_workflow_keeps_the_ref_group(sup):
    older = _run(1, 60, event="workflow_dispatch", head_branch="stack/1", head_sha="a" * 40)
    newer = _run(2, 30, event="workflow_dispatch", head_branch="stack/1", head_sha="b" * 40)

    selected = _select(sup, [older, newer], _paths(sup, {WITH_GROUP: frozenset({"push"})}))
    assert [r["run_number"] for r in selected] == [1]


def test_the_real_workflows_report_only_coverage_as_commit_keyed(sup):
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    keyed = {path.rsplit("/", 1)[-1]: events for path, events in paths.per_commit.items()}

    assert "ci.yml" not in keyed, "#23060: ci.yml has no push run, so its group is ref-keyed"
    assert keyed["coverage.yml"] is None
    assert "self-hosted-runner-health.yml" not in keyed


# #23061 review: a group keyed on ``github.run_id`` for one event gives every run of that event its own group.
VISUAL_GROUP = (
    "  group: visual-${{ github.event_name }}-"
    "${{ github.event_name == 'workflow_dispatch' && github.run_id || github.sha }}\n"
)


def _run_specific(sup, group_line):
    return sup.run_specific_group_events(
        f"on: push\n\nconcurrency:\n{group_line}  cancel-in-progress: true\n\njobs: {{}}\n"
    )


def test_a_run_id_arm_names_its_event_and_a_ref_group_names_none(sup):
    assert _run_specific(sup, VISUAL_GROUP) == frozenset({"workflow_dispatch"})
    assert _run_specific(sup, REF_GROUP) == frozenset()


def test_two_dispatches_on_one_commit_of_a_run_id_group_do_not_supersede_each_other(sup):
    older = _run(1, 60, event="workflow_dispatch", head_branch="a", head_sha="a" * 40)
    newer = _run(2, 30, event="workflow_dispatch", head_branch="b", head_sha="a" * 40)
    paths = sup.ConcurrencyPaths({WITH_GROUP}, {WITH_GROUP: None}, {WITH_GROUP: frozenset({"workflow_dispatch"})})

    assert sup.concurrency_group_key(older, paths.per_commit, paths.run_specific) != sup.concurrency_group_key(
        newer, paths.per_commit, paths.run_specific
    )
    assert _select(sup, [older, newer], paths) == []


def test_another_event_of_a_run_id_group_workflow_still_groups_per_commit(sup):
    older = _run(1, 60, event="push", head_branch="main", head_sha="a" * 40)
    newer = _run(2, 30, event="push", head_branch="main", head_sha="a" * 40)
    paths = sup.ConcurrencyPaths({WITH_GROUP}, {WITH_GROUP: None}, {WITH_GROUP: frozenset({"workflow_dispatch"})})

    assert [r["run_number"] for r in _select(sup, [older, newer], paths)] == [1]


# #23061 review: coverage.yml holds ``pr-<N>`` for a dispatch that sets ``inputs.pr_number``; the run record carries no inputs.
INPUT_GROUP = "  group: cov-${{ inputs.pr_number && format('pr-{0}', inputs.pr_number) || format('{0}-{1}', github.event_name, github.sha) }}\n"


def _input_keyed(sup, group_line):
    return sup.input_keyed_group_events(
        f"on: push\n\nconcurrency:\n{group_line}  cancel-in-progress: true\n\njobs: {{}}\n"
    )


def test_an_inputs_arm_marks_dispatch_ambiguous_and_a_plain_group_does_not(sup):
    assert _input_keyed(sup, INPUT_GROUP) == frozenset({"workflow_dispatch"})
    assert _input_keyed(sup, VISUAL_GROUP) == frozenset()
    assert _input_keyed(sup, REF_GROUP) == frozenset()


def test_the_real_coverage_workflow_dispatch_is_ambiguous_and_never_a_predecessor(sup):
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    coverage = next(p for p in paths if p.endswith("coverage.yml"))
    assert paths.input_keyed[coverage] == frozenset({"workflow_dispatch"})
    older = _run(1, 60, event="workflow_dispatch", head_branch="a", head_sha="a" * 40, path=coverage)
    newer = _run(2, 30, event="workflow_dispatch", head_branch="b", head_sha="a" * 40, path=coverage)
    assert _select(sup, [older, newer], paths) == []


def test_two_dispatches_on_one_stack_ref_of_the_real_ci_workflow_still_supersede(sup):
    """#23061 review: ci.yml holds the ref group for a stack dispatch (empty pr_number), so its runs still group."""
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    ci = next(p for p in paths if p.endswith("/ci.yml"))
    for title in ("stack stack/1700 @ " + "a" * 40, "stack stack/1700: PRs 1 2"):  # both run-name forms (#23643)
        older = _run(1, 60, event="workflow_dispatch", head_branch="stack/1700", display_title=title, path=ci)
        newer = _run(2, 30, event="workflow_dispatch", head_branch="stack/1700", display_title=title, path=ci)
        assert [r["run_number"] for r in _select(sup, [older, newer], paths)] == [1]


def test_a_dispatch_for_a_pull_request_groups_by_its_number_not_its_ref(sup):
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    ci = next(p for p in paths if p.endswith("/ci.yml"))
    one = _run(1, 60, event="workflow_dispatch", head_branch="main", display_title="PR #5 @ " + "a" * 40, path=ci)
    two = _run(2, 30, event="workflow_dispatch", head_branch="main", display_title="PR #6 @ " + "a" * 40, path=ci)
    same = _run(3, 20, event="workflow_dispatch", head_branch="main", display_title="PR #5 @ " + "b" * 40, path=ci)
    assert [r["run_number"] for r in _select(sup, [one, two, same], paths)] == [1]


def test_an_unidentifiable_dispatch_stays_its_own_group(sup):
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    ci = next(p for p in paths if p.endswith("/ci.yml"))
    older = _run(1, 60, event="workflow_dispatch", head_branch="x", display_title="CI", path=ci)
    newer = _run(2, 30, event="workflow_dispatch", head_branch="x", display_title="CI", path=ci)
    assert _select(sup, [older, newer], paths) == []


def test_two_manual_dispatches_on_one_ref_of_a_ref_fallback_workflow_still_supersede(sup):
    """#23061 review: empty inputs title the run with the workflow name and fall the group back to the ref."""
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    sweep = next(p for p in paths if p.endswith("import-hermeticity-sweep.yml"))
    assert paths.ref_fallback[sweep] == "import-hermeticity-sweep"
    older = _run(
        1, 60, event="workflow_dispatch", head_branch="main", display_title="import-hermeticity-sweep", path=sweep
    )
    newer = _run(
        2, 30, event="workflow_dispatch", head_branch="main", display_title="import-hermeticity-sweep", path=sweep
    )
    other = _run(
        3, 20, event="workflow_dispatch", head_branch="dev", display_title="import-hermeticity-sweep", path=sweep
    )
    assert [r["run_number"] for r in _select(sup, [older, newer, other], paths)] == [1]


def test_a_run_id_or_sha_fallback_names_no_ref_group(sup):
    paths = sup.concurrency_workflow_paths(str(repo_root() / ".github" / "workflows"))
    for suffix in ("actionlint.yml", "coverage.yml", "wiki.yml"):
        assert next(p for p in paths if p.endswith(suffix)) not in paths.ref_fallback, suffix
