# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The smoke HTTP probes are bounded, and a hung login step is bounded and diagnosed (#23391)."""

from __future__ import annotations

import re

import yaml
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

_LIB = repo_root() / ".github" / "smoke" / "lib.sh"
_WF = repo_root() / ".github" / "workflows" / "_gate-docker-smoke.yml"
_STEP = "The SLM reads autobot_users, and logs in with that database down (#19406)"


def _steps():
    doc = yaml.safe_load(_WF.read_text(encoding="utf-8"))
    return doc["jobs"]["docker-smoke"]["steps"]


def _step(prefix):
    return next(s for s in _steps() if s.get("name", "").startswith(prefix))


_INJECT = 'set -- wget -T "$SMOKE_HTTP_TIMEOUT_S" --tries="$SMOKE_HTTP_TRIES" "$@"'


def test_fe_bounds_every_wget_it_runs_and_the_in_container_wgets_carry_the_bounds():
    text = _LIB.read_text(encoding="utf-8")
    fe = text[text.index("fe() {") : text.index("\n}\n", text.index("fe() {"))]
    assert 'if [ "${1:-}" = wget ]; then' in fe and _INJECT in fe, "fe is the one place a wget gets its bounds"
    # fe_http and fe_ctype run wget inside an `sh -c` string, which fe cannot rewrite: they carry the bounds themselves
    assert 'wget -T "$t" --tries="$n"' in text and 'sh "$SMOKE_HTTP_TIMEOUT_S" "$SMOKE_HTTP_TRIES" "$@"' in text
    # fe_ctype's inner sh reads the timeout and tries as $2 and $3, so they must follow its URL argument in that order
    assert 'sh "$1" "$SMOKE_HTTP_TIMEOUT_S" "$SMOKE_HTTP_TRIES"' in text and 'wget -T "$2" --tries="$3"' in text
    inner = [c for c in re.findall(r"wget [^\n]*", text) if "-O" in c and not c.startswith("wget -q -O /dev/null")]
    assert inner and all("-T " in c and "--tries=" in c for c in inner), inner
    assert 'SMOKE_HTTP_TIMEOUT_S="${SMOKE_HTTP_TIMEOUT_S:-20}"' in text
    assert 'SMOKE_HTTP_TRIES="${SMOKE_HTTP_TRIES:-1}"' in text


def test_every_wget_in_the_workflows_goes_through_fe_or_a_bounding_helper():
    """A bare `wget` in a smoke step would bypass fe's bounds; every one must be `fe wget` or a lib.sh helper."""
    sites = []
    for wf in sorted(repo_root().glob(".github/workflows/*.yml")):
        text = wf.read_text(encoding="utf-8")
        if ".github/smoke/lib.sh" not in text:
            continue
        for line in text.splitlines():
            code = strip_trailing_comment(line, ("#",), escapes=True)  # quote-aware (#17941)
            if re.search(r"\bwget\b", code):
                sites.append((wf.name, code.strip()))
    assert sites, "the smoke workflows run wget"
    for name, code in sites:
        assert re.search(r"\bfe wget\b", code), (name, code)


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


def test_the_diagnosis_step_is_bounded_too():
    assert _step("Diagnose a failed or cancelled SLM login check").get("timeout-minutes") == 5
