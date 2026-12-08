# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The split durations are cached by one workflow and restored by every reader (#22743, was #17313).

`.test_durations` and `.test_durations_slm` are measurement output, not source. `test-durations.yml`
measures the suite and saves both files to the Actions cache; every workflow that splits on them
restores them first through `.github/actions/restore-test-durations`. A miss is a cold cache, which
costs balance and never correctness, because each splitter has a no-file path (pinned below).

The intent of the #17313 guard is kept: measuring must end in storing, and an empty or truncated file
must never replace a good one.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml
from repo_tests import _preboard_guard_lane_support as lane_support
from repo_tests._paths import repo_root
from repo_tests.stable_shard import build_bucket_table, load_module_weights

ROOT = repo_root()
WORKFLOWS = ROOT / ".github" / "workflows"
RESTORE = ROOT / ".github" / "actions" / "restore-test-durations" / "action.yml"
FILES = (".test_durations", ".test_durations_slm")
STAMP = ".test_durations_stamp"
#: What one cache entry holds: the durations plus the stamp that dates their measurement.
ENTRY = (*FILES, STAMP)
#: Every workflow that splits on the durations, and the lane that does it.
READERS = ("ci.yml", "coverage.yml", "dispatch-preboard-guards.yml")
KEY_PREFIX = "test-durations-"


def _steps(path) -> list[dict]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if "runs" in doc:
        return doc["runs"]["steps"]
    return [step for job in doc["jobs"].values() for step in job.get("steps", [])]


def _save_step() -> dict:
    saves = [
        s for s in _steps(WORKFLOWS / "test-durations.yml") if str(s.get("uses", "")).startswith("actions/cache/save@")
    ]
    assert len(saves) == 1, "test-durations.yml must save the durations to the Actions cache exactly once"
    return saves[0]


def test_the_measuring_workflow_saves_both_files_to_the_cache() -> None:
    save = _save_step()
    paths = save["with"]["path"].split()
    assert sorted(paths) == sorted(ENTRY), f"the cache entry must hold exactly {ENTRY}, got {paths}"
    assert save["with"]["key"].startswith(KEY_PREFIX), "the save key must sit under the prefix the readers restore"
    assert (
        "hashFiles(" in save["with"]["key"]
    ), "a cache entry is immutable: it is keyed by content, never by run (#22924)"
    assert "run_id" not in save["with"]["key"]


def test_the_save_is_scoped_to_the_default_branch_and_fails_closed() -> None:
    steps = _steps(WORKFLOWS / "test-durations.yml")
    check = next(s for s in steps if s.get("id") == "durations-check")
    assert "default_branch" in check["if"], "a pull-request ref's cache is not readable by other pull requests"
    assert "inputs.pr_number == ''" in check["if"], "a PR-pinned dispatch only exercises the workflow"
    assert '[ -s "$f" ]' in check["run"], "no emptiness check before the save"
    assert "fewer than 100 timings" in check["run"], "no check that the run measured the suite"
    assert "durations-check" in _save_step()["if"], "the save must wait for the check"


def test_the_measuring_job_never_holds_a_write_token() -> None:
    """The job runs the whole suite; no test, fixture or import may reach a write scope (#17313, #20825)."""
    doc = yaml.safe_load((WORKFLOWS / "test-durations.yml").read_text(encoding="utf-8"))
    perms = doc["jobs"]["store-durations"].get("permissions") or {}
    assert not {k: v for k, v in perms.items() if v == "write"}, f"write scope in the suite-running job: {perms}"
    assert "land" not in doc["jobs"], "the PR-opening land job is gone: nothing commits the durations any more"


def test_the_restore_action_restores_both_files_by_prefix() -> None:
    steps = _steps(RESTORE)
    restore = [s for s in steps if str(s.get("uses", "")).startswith("actions/cache/restore@")]
    assert len(restore) == 1, "the restore action must hold exactly one cache restore"
    with_ = restore[0]["with"]
    assert sorted(with_["path"].split()) == sorted(ENTRY)
    assert with_["restore-keys"].split() == [KEY_PREFIX], "readers must take the newest entry under the save prefix"
    assert with_["key"].startswith(KEY_PREFIX) and "run_id" not in with_["key"], "an exact key that never matches"
    assert "fail-on-cache-miss" not in with_, "a cold cache must not fail the run"


#: A step that splits on the durations: pytest and the splitter read ``.test_durations`` directly in
#: ci.yml and coverage.yml; the preboard lane reads it through ``preboard_guard_lane.py durations``,
#: which writes the ``durations.json`` it then hands to ``--shard-durations``.
DIRECT_READ = re.compile(r"--(shard-)?durations(-path)? \.test_durations")
LANE_READ = re.compile(r"preboard_guard_lane\.py durations\b")
SPLIT = re.compile(DIRECT_READ.pattern + "|" + LANE_READ.pattern)
MARKER = "restore-test-durations"


def _jobs(path) -> dict[str, list[dict]]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {name: job.get("steps", []) for name, job in doc["jobs"].items()}


def _splits(step: dict) -> bool:
    return bool(SPLIT.search(str(step.get("run", ""))))


def _restore_problem(steps: list[dict]) -> str | None:
    """Why this job's splits are not covered by a restore in the same job, or None."""
    restore_at = [i for i, s in enumerate(steps) if MARKER in str(s.get("uses", ""))]
    split_at = [i for i, s in enumerate(steps) if _splits(s)]
    if not restore_at:
        return "splits on the durations and never restores them"
    return None if min(restore_at) < min(split_at) else "restores the durations after the first split"


@pytest.mark.parametrize("workflow", READERS)
def test_every_reader_restores_before_it_splits(workflow: str) -> None:
    """The restore must sit in the SAME job as each split: another job's restore is not on this runner."""
    splitting = {name: steps for name, steps in _jobs(WORKFLOWS / workflow).items() if any(map(_splits, steps))}
    assert splitting, f"{workflow}: no job splits on the durations, so this guard is vacuous"
    for name, steps in splitting.items():
        assert _restore_problem(steps) is None, f"{workflow} job {name} {_restore_problem(steps)}"


def test_the_workflow_reads_are_covered_by_a_restore() -> None:
    """A workflow that reads the files must be in READERS (and so restore), and every reader must still read."""
    readers = {
        p.name
        for p in ROOT.glob(".github/workflows/*.yml")
        if p.name != "test-durations.yml" and SPLIT.search(p.read_text(encoding="utf-8"))
    }
    assert readers == set(READERS), f"workflows reading the durations: {sorted(readers)}; guarded: {READERS}"


def test_a_reader_without_a_restore_in_its_job_is_reported() -> None:
    """Contrast: unrestored and late-restored splits are reported; a restore first is clean."""
    reader = {"run": "python -m pytest --shard-durations x --durations-path .test_durations"}
    lane = {"run": "python3 pipeline-scripts/preboard_guard_lane.py durations --out d.json"}
    restore = {"uses": "./.github/actions/restore-test-durations"}
    assert _restore_problem([reader]) == "splits on the durations and never restores them"
    assert _restore_problem([lane]) == "splits on the durations and never restores them"
    assert _restore_problem([reader, restore]) == "restores the durations after the first split"
    assert _restore_problem([restore, reader]) is None
    assert _restore_problem([restore, lane]) is None


def test_the_durations_are_not_tracked() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for name in ENTRY:
        assert f"/{name}" in gitignore or name in gitignore, f"{name} is not in .gitignore"


def test_a_cold_cache_falls_back_to_the_mean_duration(tmp_path) -> None:
    """The splitter's no-file path: no durations assigns by hash, reaches every shard, and does not raise."""
    assert load_module_weights(tmp_path / ".test_durations") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{truncated", encoding="utf-8")
    assert load_module_weights(bad) == {}
    table = build_bucket_table({}, 12, 512)
    assert set(table) == set(range(12)), "with no durations every shard must still receive buckets"


def test_pytest_split_has_the_same_no_file_path() -> None:
    """coverage.yml splits with pytest-split, whose plugin treats a missing file as no durations."""
    import inspect

    import pytest_split.plugin as plugin

    source = inspect.getsource(plugin.Base.__init__)
    assert "FileNotFoundError" in source and "cached_durations = {}" in source


def test_a_present_cache_entry_is_read_like_a_committed_file(tmp_path) -> None:
    path = tmp_path / ".test_durations"
    path.write_text(json.dumps({"repo_tests/a_test.py::t": 2.0, "repo_tests/a_test.py::u": 1.0}), encoding="utf-8")
    assert load_module_weights(path) == {"repo_tests/a_test.py": 3000}


@pytest.fixture(scope="module")
def lane():
    yield from lane_support.load_lane()


def _lane_tree(lane, tmp_path, record: dict[str, float] | None):
    """A tree whose pytest.ini names every guard root; *record* None leaves ``.test_durations`` absent."""
    for guard_root in lane.GUARD_ROOTS:
        (tmp_path / guard_root).mkdir(parents=True, exist_ok=True)
    paths = "".join(f"    {r}\n" for r in lane.GUARD_ROOTS)
    (tmp_path / "pytest.ini").write_text(f"[pytest]\ntestpaths =\n{paths}", encoding="utf-8")
    if record is not None:
        (tmp_path / lane.DURATIONS_FILE).write_text(json.dumps(record), encoding="utf-8")
    return tmp_path


def test_a_cold_cache_loosens_the_preboard_lane_floor_to_one_and_requires_no_files(lane, tmp_path) -> None:
    """The loosening is deliberate (#22743): no record means floor 1 (something must run), no required files."""
    cold = _lane_tree(lane, tmp_path / "cold", None)
    assert lane.floor_for(cold) == 1
    assert lane.required_files(cold, lane.guard_roots(cold)) == []


def test_a_warm_cache_tightens_the_preboard_lane_floor_and_requires_recorded_files(lane, tmp_path) -> None:
    """Contrast: with a record the floor is a share of it and each recorded, existing file is required."""
    warm = _lane_tree(lane, tmp_path / "warm", {f"repo_tests/m{i}_test.py::t": 0.1 for i in range(10)})
    (warm / "repo_tests" / "m0_test.py").write_text("", encoding="utf-8")
    assert lane.floor_for(warm) == 9
    assert lane.required_files(warm, lane.guard_roots(warm)) == ["repo_tests/m0_test.py"]
