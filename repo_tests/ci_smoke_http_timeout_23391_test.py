# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The smoke HTTP probes are bounded, and a hung login step is bounded and diagnosed (#23391)."""

from __future__ import annotations

import re

import yaml
from repo_tests._paths import repo_root

_LIB = repo_root() / ".github" / "smoke" / "lib.sh"
_WF = repo_root() / ".github" / "workflows" / "_gate-docker-smoke.yml"
_STEP = "The SLM reads autobot_users, and logs in with that database down (#19406)"


def _steps():
    doc = yaml.safe_load(_WF.read_text(encoding="utf-8"))
    return doc["jobs"]["docker-smoke"]["steps"]


def _step(prefix):
    return next(s for s in _steps() if s.get("name", "").startswith(prefix))


def test_every_wget_is_bounded_by_the_env_backed_settings():
    text = _LIB.read_text(encoding="utf-8")
    calls = re.findall(r"wget [^\n]*", text)
    code = [c for c in calls if "-O" in c]
    assert len(code) == 3, code
    for call in code:
        assert re.search(r'-T "?\$(\{?SMOKE_HTTP_TIMEOUT_S\}?|t|2)"?', call), call
        assert "--tries=" in call, call
    # fe_ctype's inner sh reads the timeout and tries as $2 and $3, so they must follow its URL argument in that order
    assert 'sh "$1" "$SMOKE_HTTP_TIMEOUT_S" "$SMOKE_HTTP_TRIES"' in text
    assert 'wget -T "$2" --tries="$3"' in text
    assert 'SMOKE_HTTP_TIMEOUT_S="${SMOKE_HTTP_TIMEOUT_S:-20}"' in text
    assert 'SMOKE_HTTP_TRIES="${SMOKE_HTTP_TRIES:-1}"' in text


def test_the_login_step_has_its_own_timeout():
    assert _step(_STEP)["timeout-minutes"] <= 15


def test_a_failed_or_cancelled_run_is_diagnosed():
    steps = _steps()
    names = [s.get("name") for s in steps]
    diag = _step("Diagnose a failed or cancelled SLM login check")
    assert names.index(diag["name"]) > names.index(_STEP)
    assert diag["if"] == "failure() || cancelled()"
    for svc in ("autobot-slm", "autobot-slm-postgres", "autobot-postgres"):
        assert svc in diag["run"]


def test_the_health_wait_ends_at_its_deadline_inside_a_step_bound():
    step = _step("Wait for services to be healthy")
    assert step.get("timeout-minutes") == 20, "the wait fails by name before the 45-minute job cap cancels it"
    assert "deadline=$((SECONDS + 900))" in step["run"] and "[ $SECONDS -lt $deadline ]" in step["run"]


def test_every_direct_wget_in_the_workflow_is_bounded_and_the_diagnosis_too():
    run = "\n".join(s.get("run", "") for s in _steps())
    direct = re.findall(r"fe wget [^\n]*", run)
    assert direct and all('-T "$SMOKE_HTTP_TIMEOUT_S" --tries="$SMOKE_HTTP_TRIES"' in c for c in direct), direct
    assert _step("Diagnose a failed or cancelled SLM login check").get("timeout-minutes") == 5
