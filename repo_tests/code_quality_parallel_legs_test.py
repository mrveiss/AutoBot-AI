# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code-quality gate body runs as parallel legs behind one unchanged aggregate (#22918).

Pins: the legs share no `needs` edge, so they run side by side; the aggregate keeps the job id and name the required
`code-quality` gate has always been fed by, and is the only producer of the `ok` output ci.yml reads; Black, isort,
flake8 and autoflake check the whole tree on every run (no pre-flight tier exists, owner rule 2026-12-09); every cache
key is content-only; and the mypy cache is content-keyed with a warm fallback. Each guard asserts its population is
non-empty before it asserts anything about it (MEASUREMENT_DISCIPLINE.md).
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_BODY = _ROOT / ".github/workflows/_gate-code-quality.yml"
_CI = _ROOT / ".github/workflows/ci.yml"
_TOOLS_ACTION = _ROOT / ".github/actions/quality-tools-venv/action.yml"
_CACHE_WARM = _ROOT / ".github/workflows/cache-warm.yml"

AGGREGATE_ID = "audit"
AGGREGATE_NAME = "Code Quality Audit"
LEGS = ("format-lint", "type-check", "audits", "codeql-ceiling")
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
    assert "preflight" not in jobs["run-code-quality"]["with"], "no pre-flight tier exists"
    verdict = next(s for s in jobs["code-quality"]["steps"] if str(s.get("uses", "")).endswith("gate-verdict"))
    assert verdict["with"]["work-ok"] == "${{ needs.run-code-quality.outputs.ok == 'true' }}"


def _tool_steps(job: str, tool: str) -> list[dict]:
    return [s for s in _jobs()[job]["steps"] if f"-m {tool}" in str(s.get("run", ""))]


def test_each_file_level_check_runs_over_the_whole_tree_on_every_run() -> None:
    for tool in ("black", "isort", "flake8", "autoflake"):
        (tree,) = _tool_steps("format-lint", tool)
        assert "if" not in tree, f"{tool}: the whole-tree step has no scope condition"
        assert f"hook_scope.py {tool} --" in tree["run"], f"{tool}: the whole scope is the hook's (#22600)"


def test_the_type_checks_run_on_every_run() -> None:
    informational = [s for s in _jobs()["type-check"]["steps"] if "(informational)" in str(s.get("name", ""))]
    assert len(informational) == 2, "backend and slm"
    assert [s["name"] for s in informational if "if" in s] == []
    required = _step("type-check", "Type-check autobot_shared (required)")
    assert "if" not in required, "the required mypy run is on every run"


def _cache_steps(job: str) -> list[dict]:
    return [s for s in _jobs()[job]["steps"] if str(s.get("uses", "")).startswith("actions/cache@")]


def test_the_mypy_cache_is_restored_with_a_content_key_and_a_warm_fallback() -> None:
    mypy_cache = [s for s in _cache_steps("type-check") if s["with"]["path"] == ".mypy_cache"]
    assert len(mypy_cache) == 1
    assert mypy_cache[0].get("if") == "runner.environment != 'self-hosted'", (
        "the Actions cache restores on every GitHub-hosted run; the self-hosted pool, whose uplink cannot upload "
        "it (#22975), has the host cache below"
    )
    assert mypy_cache[0]["with"]["restore-keys"], "restore-keys give a warm partial cache"
    key_step = _step("type-check", "Compute the mypy cache key")
    assert "hashFiles('requirements*.txt'" in str(key_step["env"]), "the key carries the requirements hash"
    assert "hashFiles('.github/workflows/_gate-code-quality.yml')" in str(key_step["env"]), "and the mypy pin"


def test_issue_22918_the_mypy_cache_also_hits_on_the_self_hosted_pool() -> None:
    """Hosted and host caches share one key and one restore prefix; the host one copies in before mypy and back out after."""
    steps = _jobs()["type-check"]["steps"]
    names = [s.get("name", "") for s in steps]
    restore = _step("type-check", "Restore the mypy incremental cache (host)")
    save = _step("type-check", "Keep the mypy incremental cache on the host")
    assert restore["if"] == "runner.environment == 'self-hosted'"
    assert restore["env"] == {
        "MYPY_KEY": "${{ steps.mypy-key.outputs.key }}",
        "MYPY_PREFIX": "${{ steps.mypy-key.outputs.prefix }}",
    }, "the same key and prefix the hosted cache uses"
    assert 'host_venv_cache.sh mypy-restore "$MYPY_KEY" "$MYPY_PREFIX" .mypy_cache' in restore["run"]
    assert 'host_venv_cache.sh mypy-save "$MYPY_KEY" .mypy_cache' in save["run"]
    assert "steps.mypy-slm.outcome == 'success'" in save["if"], "a partial cache never replaces a full one"
    assert "steps.mypy-key.outputs.key != ''" in save["if"] and "inputs.trusted" in save["if"]
    assert restore["continue-on-error"] is True and save["continue-on-error"] is True
    first_mypy = names.index("Type-check autobot_shared (required)")
    assert names.index(restore["name"]) < first_mypy < names.index(save["name"]), "restore, then mypy, then save"


def test_every_cache_key_is_content_only() -> None:
    steps = [s for leg in LEGS for s in _jobs()[leg]["steps"] if str(s.get("id", "")).endswith("key")]
    tools = yaml.safe_load(_TOOLS_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    steps += [s for s in tools if str(s.get("id", "")).endswith("key")]
    assert len(steps) >= 2, "the population (key-computing steps) must not read as empty"
    assert [s["name"] for s in steps if UNSTABLE_KEY.search(str(s["run"]) + str(s.get("env", "")))] == []


def _content_hash(pins_hash: str) -> bool:
    """True when a caller's ``pins-hash`` is a ``hashFiles(...)`` expression and nothing else."""
    return bool(re.fullmatch(r"\$\{\{ hashFiles\([^)]*\) \}\}", pins_hash))


@pytest.mark.parametrize(
    ("pins_hash", "accepted"),
    [
        ("${{ hashFiles('a.yml', 'b.txt') }}", True),
        ("${{ github.sha }}", False),
        ("${{ hashFiles('a.yml') }}-${{ github.sha }}", False),
    ],
    ids=["hash-files", "commit-sha", "hash-plus-sha"],
)
def test_the_pins_hash_detector(pins_hash: str, accepted: bool) -> None:
    assert _content_hash(pins_hash) is accepted


def test_every_caller_keys_the_tool_venv_on_file_content() -> None:
    passed = [
        str(s.get("with", {}).get("pins-hash", ""))
        for leg in LEGS
        for s in _jobs()[leg]["steps"]
        if str(s.get("uses", "")).endswith("quality-tools-venv")
    ]
    assert passed, "the population (callers of the venv action) must not read as empty"
    assert [value for value in passed if not _content_hash(value)] == []


def test_tools_come_from_the_cached_virtualenv_never_a_bare_install_per_run() -> None:
    installs = 0
    for leg in LEGS:
        for step in _jobs()[leg]["steps"]:
            if "pip install" in str(step.get("run", "")):
                installs += 1
                assert step["if"] == "steps.tools.outputs.hit != 'true'", f"{leg}: {step['name']}"
    assert installs >= 3, "the population (tool install steps) must not read as empty"


def test_issue_22918_every_tool_venv_comes_from_the_one_action_on_hosted_and_self_hosted_runners() -> None:
    """The legs restore through quality-tools-venv (Actions cache hosted, host venv cache self-hosted) and publish."""
    action = yaml.safe_load(_TOOLS_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    by_name = {s["name"]: s for s in action}
    host = by_name["Look up the host virtualenv cache (self-hosted)"]
    assert host["if"] == "inputs.mode == 'restore' && runner.environment == 'self-hosted'"
    assert "host_venv_cache.sh" in host["env"]["HOST_CACHE"] and "lookup quality-tools" in host["run"]
    hosted = by_name["Restore the tool virtualenv (hosted)"]
    assert hosted["if"] == "inputs.mode == 'restore' && runner.environment != 'self-hosted'"
    publish = by_name["Publish the built virtualenv to the host cache (self-hosted miss)"]
    assert (
        publish["if"] == "inputs.mode == 'publish' && inputs.trusted == 'true' && runner.environment == 'self-hosted'"
    )
    assert publish["env"]["NEEDED"] == "${{ inputs.hit != 'true' }}", "a hit publishes nothing"
    users = 0
    for leg in ("format-lint", "type-check", "audits"):
        uses = [s for s in _jobs()[leg]["steps"] if s.get("uses") == "./.github/actions/quality-tools-venv"]
        assert [s.get("with", {}).get("mode", "restore") for s in uses] == ["restore", "publish"], leg
        users += 1
        restore_id = next(s["id"] for s in uses if "id" in s)
        assert uses[1]["with"]["hit"] == f"${{{{ steps.{restore_id}.outputs.hit }}}}", leg
    assert users == 3


def test_main_writes_the_mypy_cache_the_stacks_read() -> None:
    """A branch reads only its own caches and main's, so main runs this same type-check job: one key, one set of calls."""
    warm = yaml.safe_load(_CACHE_WARM.read_text(encoding="utf-8"))["jobs"]["mypy"]
    assert warm["uses"] == f"./{_BODY.relative_to(_ROOT).as_posix()}"
    assert warm["with"] == {"cache-warm": True}, "no other input: the runner and the rest are the defaults"
    assert warm["if"] == "github.ref == 'refs/heads/main'"
    assert warm["permissions"] == _body()["permissions"], "a caller may not grant less than the called workflow"
    (cache,) = [s for s in _cache_steps("type-check") if s["with"]["path"] == ".mypy_cache"]
    assert cache["with"]["key"] == (
        "${{ steps.mypy-key.outputs.key }}${{ inputs.cache-warm && format('-{0}', hashFiles('autobot_shared/**/*.py', "
        "'autobot-backend/**/*.py', 'autobot-slm-backend/**/*.py')) || '' }}"
    ), "main's key extends the stack's by the hash of the checked sources: a prefix match, and unchanged code saves nothing"


def test_a_warm_run_is_the_type_check_leg_alone_and_findings_do_not_fail_it() -> None:
    assert _body()[True]["workflow_call"]["inputs"]["cache-warm"]["default"] is False
    assert "if" not in _jobs()["type-check"]
    for leg in ("format-lint", "audits", "codeql-ceiling"):
        assert _jobs()[leg]["if"] == "${{ !inputs.cache-warm }}", leg
    assert "!inputs.cache-warm" in _jobs()[AGGREGATE_ID]["if"]
    required = _step("type-check", "Type-check autobot_shared (required)")
    assert required["continue-on-error"] == "${{ inputs.cache-warm }}"
