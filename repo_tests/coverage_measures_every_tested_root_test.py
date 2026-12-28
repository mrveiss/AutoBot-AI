# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The nightly measures every tested root and codecov waits for the real upload count (#23159).

`--cov` targets were a hand-kept list of two packages next to a thirteen-root pytest list, and
`after_n_builds` waited for twelve uploads when the workflow made one.
"""

import configparser
import re

import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_COVERAGE = (_ROOT / ".github" / "workflows" / "coverage.yml").read_text(encoding="utf-8")
_SLM = "autobot-slm-backend"


def _testpaths() -> list[str]:
    parser = configparser.ConfigParser()
    parser.read(_ROOT / "pytest.ini", encoding="utf-8")
    return parser["pytest"]["testpaths"].split()


def test_no_hand_listed_cov_target() -> None:
    assert not re.findall(r"--cov=[\w./-]+", _COVERAGE), "derive --cov targets from testpaths, never list them"


def test_both_sessions_derive_cov_targets_from_testpaths() -> None:
    derivations = re.findall(r"p\[p\.sections\(\)\[0\]\]\['testpaths'\].*?== (True|False)\]", _COVERAGE)
    assert sorted(derivations) == ["False", "True"]
    assert _SLM in _testpaths()


def _run_text(workflow_text: str) -> str:
    """The executable ``run`` content of every step: a YAML comment that names ``|| echo`` is not a command."""
    jobs = yaml.safe_load(workflow_text)["jobs"]
    return "\n".join(s["run"] for job in jobs.values() for s in job.get("steps", []) if "run" in s)


def _swallows_exit_status(workflow_text: str) -> bool:
    return "|| echo" in _run_text(workflow_text)


def test_a_failing_test_step_fails_the_job() -> None:
    assert not _swallows_exit_status(_COVERAGE)


def test_the_exit_status_detector_reads_commands_not_comments() -> None:
    swallowing = "jobs:\n  j:\n    steps:\n      - run: pytest || echo ignored\n"
    only_a_comment = "jobs:\n  j:\n    steps:\n      # no `|| echo` here\n      - run: pytest\n"
    assert _swallows_exit_status(swallowing), "a swallowed exit status must trip the detector"
    assert not _swallows_exit_status(only_a_comment), "a comment must not"


def test_after_n_builds_equals_the_upload_count() -> None:
    uploads = len(re.findall(r"uses:\s*codecov/codecov-action@", _COVERAGE))
    declared = int(re.search(r"after_n_builds:\s*(\d+)", (_ROOT / "codecov.yml").read_text(encoding="utf-8"))[1])
    assert uploads == declared == 2


def test_frontend_lcov_uploads_from_the_nightly() -> None:
    assert "flags: frontend" in _COVERAGE
    assert "npm run test:coverage" in _COVERAGE


def _job(name: str) -> str:
    """The text of one top-level job of coverage.yml."""
    return re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", _COVERAGE, re.S | re.M)[1]


def test_frontend_coverage_runs_only_on_the_nightly_and_a_bare_manual_dispatch() -> None:
    """A stack run (dispatched with a head SHA) gets its frontend upload from ci.yml; a second one would make three."""
    condition = re.search(r"^    if: (.+)$", _job("frontend-coverage"), re.M)[1]
    assert _runs_for_every_contract_case(condition)


def _runs(condition: str, event: str, head_sha: str) -> bool:
    expr = condition.replace("${{", " ").replace("}}", " ").replace("&&", " and ").replace("||", " or ")
    expr = expr.replace("github.event_name", repr(event)).replace("inputs.head_sha", repr(head_sha))
    names = {"__builtins__": {}, "true": True, "false": False}  # a workflow expression spells booleans lowercase
    return bool(eval(expr, names))  # noqa: S307 -- a fixed, repo-owned expression


def _runs_for_every_contract_case(condition: str) -> bool:
    """Nightly and a bare manual dispatch run; a dispatch carrying a stack head SHA does not."""
    return (
        _runs(condition, "schedule", "")
        and _runs(condition, "workflow_dispatch", "")
        and not _runs(condition, "workflow_dispatch", "0123abc")
    )


def test_the_frontend_coverage_condition_check_rejects_a_condition_that_skips_a_bare_dispatch() -> None:
    narrowed = "${{ github.event_name == 'schedule' && inputs.head_sha == '' }}"
    always = "${{ true }}"
    assert not _runs_for_every_contract_case(narrowed), "schedule-only would skip a bare manual dispatch"
    assert not _runs_for_every_contract_case(always), "a condition that also runs for a stack head SHA is wrong"
    assert _runs_for_every_contract_case("${{ github.event_name == 'schedule' || inputs.head_sha == '' }}")


def test_frontend_coverage_gets_the_frontend_gates_node_heap() -> None:
    gate = (_ROOT / ".github" / "workflows" / "_gate-frontend-test.yml").read_text(encoding="utf-8")
    heap = re.search(r"NODE_OPTIONS:\s*(--max-old-space-size=\d+)", gate)[1]
    assert f"NODE_OPTIONS: {heap}" in _job("frontend-coverage")


def test_a_failing_cov_target_derivation_fails_the_step_instead_of_being_hidden() -> None:
    """``read <<< "$(python ...)"`` swallows python's exit status; the derivation is assigned first."""
    assert not re.search(r'read -ra COV <<< "\$\(', _COVERAGE)
    assert len(re.findall(r'^\s+covs="\$\(python -I -c', _COVERAGE, re.M)) == 2
    assert len(re.findall(r'\[ -n "\$covs" \]', _COVERAGE)) == 2
