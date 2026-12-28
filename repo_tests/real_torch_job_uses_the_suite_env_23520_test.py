# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real-torch job runs in the suite's own environment, not a hand-picked subset of it (#23520).

autobot-backend/conftest.py real-loads services whose imports reach the whole requirements-ci set. The job used
to pip-install requirements files one by one (security for bcrypt, storage for sqlalchemy, then sklearn was
missing), so it fell one import short on every run. The suite environment already carries real CPU torch at the
constraints pin, so the job takes it from .github/actions/setup-python-suite and installs nothing of its own.
"""

import re

import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github/workflows/llm-optimization-real-torch.yml"
_SUITE = "./.github/actions/setup-python-suite"


def _steps() -> list:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["real-torch"]["steps"]


def _uses_suite(steps: list) -> bool:
    return any(s.get("uses") == _SUITE for s in steps)


def _own_installs(steps: list) -> list[str]:
    return [s.get("name", "?") for s in steps if "pip install" in str(s.get("run", ""))]


#: A comparison of the imported version against ``$pin`` that fails the step on a mismatch (not just a token).
_PIN_COMPARISON = re.compile(
    r"""case\s+"\$\w+"\s+in\s+[^\n]*"\$pin"[^\n]*\)\s*;;\s*\*\)[^\n]*exit\s+1"""
    r"""|\[\[?\s+"\$\w+"\s+(?:!=|-ne)\s+"\$pin"\s+\]\]?\s*&&[^\n]*exit\s+1"""
)


def _enforces_the_pin(steps: list) -> bool:
    return any(
        "constraints/shared.txt" in run and "import torch" in run and _PIN_COMPARISON.search(run)
        for run in (str(s.get("run", "")) for s in steps)
    )


def test_the_job_builds_its_environment_with_the_suite_action() -> None:
    assert _uses_suite(_steps()), f"the real-torch job must use {_SUITE}"


def test_the_job_installs_no_packages_of_its_own() -> None:
    installs = _own_installs(_steps())
    assert not installs, f"the suite environment is the only install; these steps add their own: {installs}"


def test_the_job_checks_torch_against_the_declared_pin() -> None:
    assert _enforces_the_pin(_steps()), "no step fails the job when the imported torch differs from the pin"


_CHECK = (
    "pin=$(grep -m1 -E '^torch==' constraints/shared.txt | sed 's/^torch==//')\n"
    "got=$(python -c 'import torch; print(torch.__version__)')\n"
)
_COMPARE = 'case "$got" in "$pin"|"$pin"+*) ;; *) echo "::error::mismatch"; exit 1 ;; esac\n'


def test_each_detector_accepts_a_good_job_and_rejects_a_mutated_one() -> None:
    """Contrast pairs (#23538 review): a detector that passes on token presence alone would accept both."""
    good = [{"uses": _SUITE}, {"run": _CHECK + _COMPARE}]
    assert _uses_suite(good) and not _own_installs(good) and _enforces_the_pin(good)
    assert not _uses_suite([{"run": "pytest"}])
    assert _own_installs([*good, {"name": "extra", "run": "pip install torch"}]) == ["extra"]
    no_compare = [{"uses": _SUITE}, {"run": _CHECK}]  # the version comparison was deleted
    assert not _enforces_the_pin(no_compare)
    assert not _enforces_the_pin([{"run": _COMPARE}])  # a comparison without the declared pin or the import
    echo_only = [{"run": _CHECK + 'echo "torch $got (pin $pin)"\n'}]
    assert not _enforces_the_pin(echo_only)
