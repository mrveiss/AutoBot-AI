# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The service-image pull of build-smoke-images is retried, bounded and loud (#22946).

A registry 504 on `docker compose pull` red-flagged a landing stack. The pull goes through the one shell retry
(scripts/lib/retry.sh), with attempts and backoff read from env with defaults, and a failure after the last attempt
exits with the pull's own status. The layer-cache save is not in this action (save-smoke-images-cache owns it).
"""

from __future__ import annotations

from pathlib import Path

import yaml
from repo_tests._paths import repo_root
from tools.lint._comment_syntax import strip_trailing_comment

_ACTION = Path(".github/actions/build-smoke-images/action.yml")


def _code_of(run: str) -> str:
    """The ``run`` script with comments stripped, so a commented-out retry does not satisfy the checks."""
    return "\n".join(strip_trailing_comment(line, ("#",), escapes=True) for line in run.splitlines())


def _step() -> dict:
    doc = yaml.safe_load((repo_root() / _ACTION).read_text(encoding="utf-8"))
    return next(s for s in doc["runs"]["steps"] if s.get("name") == "Build images and pull service images")


def test_the_compose_pull_goes_through_the_bounded_retry():
    run = _code_of(_step()["run"])
    assert "scripts/lib/retry.sh" in run
    assert "retry_transient" in run and "pull --ignore-buildable" in run
    assert "SMOKE_PULL_ATTEMPTS:-" in run and "SMOKE_PULL_BACKOFF_SECONDS:-" in run, "bounds come from env, with defaults"
    assert "SMOKE_PULL_TRANSIENT_ERE" in _step()["env"]


def test_a_pull_that_fails_after_the_last_attempt_exits_with_its_status():
    run = _code_of(_step()["run"])
    assert 'wait "$pull_pid" || pull_rc=$?' in run
    assert 'exit "$pull_rc"' in run


def test_the_action_does_not_save_the_layer_cache():
    text = (repo_root() / _ACTION).read_text(encoding="utf-8")
    assert "actions/cache/save" not in text
