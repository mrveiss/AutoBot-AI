# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code-quality gate body runs as parallel legs behind one unchanged aggregate (#22918).

Pins: the legs share no `needs` edge, so they run side by side; the aggregate keeps the job id and name the required
`code-quality` gate has always been fed by, and is the only producer of the `ok` output ci.yml reads; Black, isort,
flake8 and autoflake check the changed files on a pre-flight run and the whole tree otherwise, on the one tier signal
ci.yml already computes; the informational mypy runs are absent from pre-flight; every cache key is content-only; and
the flake8 reach filter keeps a diff-scoped run a subset of the whole-tree run. Each guard asserts its population is
non-empty before it asserts anything about it (MEASUREMENT_DISCIPLINE.md).
"""

from __future__ import annotations

import importlib.util
import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_BODY = _ROOT / ".github/workflows/_gate-code-quality.yml"
_CI = _ROOT / ".github/workflows/ci.yml"
_REACH = _ROOT / "scripts/ci/flake8_reach.py"

AGGREGATE_ID = "audit"
AGGREGATE_NAME = "Code Quality Audit"
LEGS = ("format-lint", "type-check", "audits", "codeql-ceiling")
TREE_ONLY = "steps.scope.outputs.mode == 'tree'"
PREFLIGHT_SKIP = "!inputs.preflight"
CHECKED_TREES = ("autobot-backend/", "autobot-slm-backend/", "autobot_shared/")
UNSTABLE_KEY = re.compile(r"run_id|run_number|github\.sha|github\.ref|date|timestamp", re.IGNORECASE)


def _body() -> dict:
    return yaml.safe_load(_BODY.read_text(encoding="utf-8"))


def _jobs() -> dict:
    return _body()["jobs"]


def _step(job: str, name_prefix: str) -> dict:
    found = [s for s in _jobs()[job]["steps"] if str(s.get("name", "")).startswith(name_prefix)]
    assert len(found) == 1, f"{job}: expected exactly one step named {name_prefix!r}, found {len(found)}"
    return found[0]


def test_the_body_is_split_into_the_expected_legs() -> None:
    assert set(_jobs()) == {AGGREGATE_ID, *LEGS}


def test_no_leg_waits_for_another_leg() -> None:
    legs = {name: _jobs()[name] for name in LEGS}
    assert len(legs) == len(LEGS), "the population (legs) must not read as empty"
    assert {name: job.get("needs") for name, job in legs.items() if job.get("needs")} == {}


def test_the_aggregate_keeps_the_required_check_name_and_waits_for_every_leg() -> None:
    aggregate = _jobs()[AGGREGATE_ID]
    assert aggregate["name"] == AGGREGATE_NAME
    assert sorted(aggregate["needs"]) == sorted(LEGS)
    assert [leg for leg in LEGS if _jobs()[leg]["name"] == AGGREGATE_NAME] == [], "only the aggregate has the name"


def _done_gaps(steps: list[dict], legs: tuple[str, ...]) -> list[str]:
    """Why the aggregate's `done` step would not fail on a failed leg: a leg it never reads, or no exit before ok."""
    (done,) = [s for s in steps if s.get("id") == "done"]
    read = str(done.get("env", {}))
    gaps = [f"does not read {leg}" for leg in legs if f"needs.{leg}.result" not in read]
    run = str(done.get("run", ""))
    if "exit 1" not in run or "ok=true" not in run or run.index("exit 1") > run.index("ok=true"):
        gaps.append(_NO_EXIT)
    return gaps


def _done_steps(env: dict, run: str) -> list[dict]:
    return [{"id": "other"}, {"id": "done", "env": env, "run": run}]


_NO_EXIT = "ok=true is not preceded by a failing exit"
_PAIR_LEGS = ("a", "b")
_PAIR_ENV = {"LEGS": "${{ needs.a.result }} ${{ needs.b.result }}"}
_PAIR_RUN = 'for r in $LEGS; do [ "$r" = success ] || exit 1; done\necho "ok=true" >> "$GITHUB_OUTPUT"'


@pytest.mark.parametrize(
    ("steps", "gaps"),
    [
        (_done_steps(_PAIR_ENV, _PAIR_RUN), []),
        (_done_steps(_PAIR_ENV, 'echo "ok=true" >> "$GITHUB_OUTPUT"'), [_NO_EXIT]),
        (_done_steps({"LEGS": "${{ needs.a.result }}"}, _PAIR_RUN), ["does not read b"]),
        (_done_steps(_PAIR_ENV, 'echo "ok=true" >> "$GITHUB_OUTPUT"\nexit 1'), [_NO_EXIT]),
        (_done_steps(_PAIR_ENV, "exit 1"), [_NO_EXIT]),
    ],
    ids=["valid", "unconditional-ok", "ignores-a-leg", "exit-after-ok", "never-writes-ok"],
)
def test_the_done_step_detector_requires_every_leg_result_and_a_failing_exit_before_ok(steps, gaps) -> None:
    assert _done_gaps(steps, _PAIR_LEGS) == gaps


def test_the_aggregate_is_the_only_producer_of_ok_and_its_last_step_gates_it() -> None:
    assert _body()[True]["workflow_call"]["outputs"]["ok"]["value"] == "${{ jobs.audit.outputs.ok }}"
    aggregate = _jobs()[AGGREGATE_ID]
    assert aggregate["outputs"]["ok"] == "${{ steps.done.outputs.ok }}"
    assert aggregate["steps"][-1]["id"] == "done"
    assert _done_gaps(aggregate["steps"], LEGS) == []
    assert "!cancelled()" in aggregate["if"], "a cancelled run has no verdict; the gate ends cancelled"
    assert [leg for leg in LEGS if "outputs" in _jobs()[leg]] == []


def test_the_gate_still_reads_the_aggregate_through_run_code_quality() -> None:
    jobs = yaml.safe_load(_CI.read_text(encoding="utf-8"))["jobs"]
    # A `uses:` reference is repo-relative with a leading `./`; derive it from _BODY, so the file is named once.
    assert jobs["run-code-quality"]["uses"] == f"./{_BODY.relative_to(_ROOT).as_posix()}"
    assert jobs["run-code-quality"]["with"]["preflight"] == "${{ needs.changes.outputs.preflight == 'true' }}"
    verdict = next(s for s in jobs["code-quality"]["steps"] if str(s.get("uses", "")).endswith("gate-verdict"))
    assert verdict["with"]["work-ok"] == "${{ needs.run-code-quality.outputs.ok == 'true' }}"


def test_the_scope_signal_is_the_preflight_input_and_nothing_else() -> None:
    scope = _step("format-lint", "Resolve the check scope")
    assert scope["env"]["PREFLIGHT"] == "${{ inputs.preflight }}"
    assert "[ \"$PREFLIGHT\" != 'true' ]" in scope["run"]
    assert "mode=tree" in scope["run"] and "mode=changed" in scope["run"]
    assert "changed .py file(s)" in scope["run"] and 'cat "$changed"' in scope["run"], "the log lists the files"


def _tool_steps(job: str, tool: str) -> list[dict]:
    return [s for s in _jobs()[job]["steps"] if f"-m {tool}" in str(s.get("run", ""))]


def test_each_file_level_check_has_a_whole_tree_step_and_a_changed_files_step() -> None:
    for tool in ("black", "isort", "flake8", "autoflake"):
        tree, changed = _tool_steps("format-lint", tool)
        assert TREE_ONLY in tree["if"], f"{tool}: the whole-tree step must be tree mode only"
        assert all(root in tree["run"] for root in CHECKED_TREES), f"{tool}: whole tree names every root"
        assert "mode == 'changed'" in changed["if"], f"{tool}: the second step is the pre-flight one"
        assert "xargs -a" in changed["run"], f"{tool}: pre-flight reads the changed-file list"
        assert not any(root in changed["run"] for root in CHECKED_TREES), f"{tool}: pre-flight checks no tree"


def test_the_flake8_changed_list_is_the_reach_filtered_one() -> None:
    _, changed = _tool_steps("format-lint", "flake8")
    assert "steps.scope.outputs.flake8_files" in changed["run"]
    assert "scripts/ci/flake8_reach.py" in _step("format-lint", "Resolve the check scope")["run"]


def test_the_informational_type_checks_are_absent_from_preflight_and_the_required_one_is_not() -> None:
    informational = [s for s in _jobs()["type-check"]["steps"] if "(informational)" in str(s.get("name", ""))]
    assert len(informational) == 2, "backend and slm"
    assert [s["name"] for s in informational if s.get("if") != "${{ " + PREFLIGHT_SKIP + " }}"] == []
    required = _step("type-check", "Type-check autobot_shared (required)")
    assert "if" not in required, "the required mypy run is on every tier"


def _cache_steps(job: str) -> list[dict]:
    return [s for s in _jobs()[job]["steps"] if str(s.get("uses", "")).startswith("actions/cache@")]


def test_the_mypy_cache_is_restored_off_preflight_with_a_content_key_and_a_warm_fallback() -> None:
    mypy_cache = [s for s in _cache_steps("type-check") if s["with"]["path"] == ".mypy_cache"]
    assert len(mypy_cache) == 1
    assert mypy_cache[0]["if"] == "${{ " + PREFLIGHT_SKIP + " }}"
    assert mypy_cache[0]["with"]["restore-keys"], "restore-keys give a warm partial cache"
    key_step = _step("type-check", "Compute the mypy cache key")
    assert "hashFiles('requirements*.txt'" in str(key_step["env"]), "the key carries the requirements hash"
    assert "hashFiles('.github/workflows/_gate-code-quality.yml')" in str(key_step["env"]), "and the mypy pin"


def test_every_cache_key_is_content_only() -> None:
    steps = [s for leg in LEGS for s in _jobs()[leg]["steps"] if str(s.get("id", "")).endswith("key")]
    assert len(steps) >= 4, "the population (key-computing steps) must not read as empty"
    assert [s["name"] for s in steps if UNSTABLE_KEY.search(str(s["run"]) + str(s.get("env", "")))] == []


def test_tools_come_from_the_cached_virtualenv_never_a_bare_install_per_run() -> None:
    installs = 0
    for leg in LEGS:
        for step in _jobs()[leg]["steps"]:
            if "pip install" in str(step.get("run", "")):
                installs += 1
                assert step["if"] == "steps.tools.outputs.cache-hit != 'true'", f"{leg}: {step['name']}"
    assert installs >= 3, "the population (tool install steps) must not read as empty"


def _reach_module():
    spec = importlib.util.spec_from_file_location("flake8_reach", _REACH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_reach_filter_drops_what_recursion_would_prune_and_keeps_the_rest() -> None:
    reach = _reach_module()
    patterns = reach.exclude_patterns("[flake8]\nexclude =\n    .git,\n    # a comment\n    tests,\n    a/anchored\n")
    assert patterns == [".git", "tests", "a/anchored"]
    paths = ["autobot_shared/x.py", "autobot_shared/tests/y.py", "a/anchored/z.py", "a/other/w.py"]
    assert reach.reached(paths, patterns) == ["autobot_shared/x.py", "a/other/w.py"]


def test_the_reach_filter_prunes_an_anchored_directory_entry_and_a_bare_name_at_any_depth() -> None:
    reach = _reach_module()
    patterns = ["infra/", "monitoring"]
    assert reach.is_pruned("infra/shared/x.py", patterns)
    assert reach.is_pruned("autobot_shared/monitoring/x.py", patterns)
    assert not reach.is_pruned("autobot_shared/infrastructure/x.py", patterns)
