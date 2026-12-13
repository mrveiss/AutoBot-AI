# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The service-image pull of build-smoke-images is retried, bounded and loud (#22946).

A registry 504 on `docker compose pull` red-flagged a landing stack. The pull goes through the one shell retry
(scripts/lib/retry.sh), with attempts and backoff read from env with defaults, and a failure after the last attempt
exits with the pull's own status. The layer-cache save is not in this action (save-smoke-images-cache owns it).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

_ACTION = Path(".github/actions/build-smoke-images/action.yml")


def _code_of(run: str) -> str:
    """The ``run`` script with comments stripped, so a commented-out retry does not satisfy the checks."""
    return "\n".join(strip_trailing_comment(line, ("#",), escapes=True) for line in run.splitlines())


def _step_of(doc: dict) -> dict:
    return next(s for s in doc["runs"]["steps"] if s.get("name") == "Build images and pull service images")


def _step() -> dict:
    return _step_of(yaml.safe_load((repo_root() / _ACTION).read_text(encoding="utf-8")))


def retry_wiring_problems(step: dict) -> list[str]:
    """What is wrong with the retry wiring of a step: the one shell retry, env-read bounds with a default above 1."""
    run, problems = _code_of(step["run"]), []
    if "scripts/lib/retry.sh" not in run:
        problems.append("does not source scripts/lib/retry.sh")
    if "retry_transient" not in run or "pull --ignore-buildable" not in run:
        problems.append("the compose pull does not go through retry_transient")
    attempts = re.search(r"SMOKE_PULL_ATTEMPTS:-(\d+)", run)
    if not attempts or int(attempts.group(1)) < 2:
        problems.append("the attempt default is missing or below 2: nothing is retried")
    if "SMOKE_PULL_BACKOFF_SECONDS:-" not in run:
        problems.append("the backoff has no env-backed default")
    if "SMOKE_PULL_TRANSIENT_ERE" not in step.get("env", {}):
        problems.append("no transient-error pattern in env")
    return problems


def exit_status_problems(step: dict) -> list[str]:
    """What is wrong with how a failed pull ends the step: ``wait`` must feed an ``exit`` with the pull's status."""
    run, problems = _code_of(step["run"]), []
    if 'wait "$pull_pid" || pull_rc=$?' not in run:
        problems.append("the pull's status is not captured from wait")
    if 'exit "$pull_rc"' not in run:
        problems.append("the step does not exit with the pull's status")
    return problems


def cache_save_problems(text: str) -> list[str]:
    """The layer-cache save belongs to save-smoke-images-cache, never to this action."""
    return ["the action saves the layer cache itself"] if "actions/cache/save" in text else []


_GOOD_RUN = """
source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"
pull_attempts="${SMOKE_PULL_ATTEMPTS:-4}"
pull_backoff="${SMOKE_PULL_BACKOFF_SECONDS:-10}"
(retry_transient "$pull_attempts" "$pull_backoff" "$E" docker compose pull --ignore-buildable --quiet) &
pull_pid=$!
wait "$pull_pid" || pull_rc=$?
exit "$pull_rc"
"""


def _fixture(run: str = _GOOD_RUN, env: dict | None = None) -> dict:
    return {
        "name": "Build images and pull service images",
        "run": run,
        "env": {"SMOKE_PULL_TRANSIENT_ERE": "x"} if env is None else env,
    }


def test_the_compose_pull_goes_through_the_bounded_retry():
    assert retry_wiring_problems(_step()) == []


def test_a_pull_that_fails_after_the_last_attempt_exits_with_its_status():
    assert exit_status_problems(_step()) == []


def test_the_action_does_not_save_the_layer_cache():
    assert cache_save_problems((repo_root() / _ACTION).read_text(encoding="utf-8")) == []


def test_contrast_a_valid_fixture_passes_every_check():
    assert retry_wiring_problems(_fixture()) == [] and exit_status_problems(_fixture()) == []
    assert cache_save_problems("steps:\n  - uses: actions/cache/restore@v6\n") == []


@pytest.mark.parametrize(
    "run, env, expected",
    [
        (_GOOD_RUN.replace("SMOKE_PULL_ATTEMPTS:-4", "SMOKE_PULL_ATTEMPTS:-0"), None, "below 2"),
        (_GOOD_RUN.replace("SMOKE_PULL_ATTEMPTS:-4", "SMOKE_PULL_ATTEMPTS"), None, "below 2"),
        (_GOOD_RUN.replace("retry_transient", "plain"), None, "retry_transient"),
        (
            _GOOD_RUN.replace('source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"', "# scripts/lib/retry.sh"),
            None,
            "retry.sh",
        ),
        (_GOOD_RUN, {}, "transient-error pattern"),
    ],
)
def test_contrast_a_broken_retry_wiring_is_rejected(run, env, expected):
    assert any(expected in p for p in retry_wiring_problems(_fixture(run, env)))


@pytest.mark.parametrize(
    "run, expected",
    [
        (_GOOD_RUN.replace('wait "$pull_pid" || pull_rc=$?', 'wait "$pull_pid" || true'), "captured"),
        (_GOOD_RUN.replace('exit "$pull_rc"', "exit 0"), "exit with"),
    ],
)
def test_contrast_a_swallowed_pull_status_is_rejected(run, expected):
    assert any(expected in p for p in exit_status_problems(_fixture(run)))


def test_contrast_a_cache_save_in_the_action_is_rejected():
    assert cache_save_problems("- uses: actions/cache/save@v6\n  with: {path: /tmp/.buildx-cache}\n")
