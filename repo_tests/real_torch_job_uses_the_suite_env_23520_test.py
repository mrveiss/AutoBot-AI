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

import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github/workflows/llm-optimization-real-torch.yml"
_SUITE = "./.github/actions/setup-python-suite"


def _steps() -> list:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["real-torch"]["steps"]


def test_the_job_builds_its_environment_with_the_suite_action() -> None:
    assert any(s.get("uses") == _SUITE for s in _steps()), f"the real-torch job must use {_SUITE}"


def test_the_job_installs_no_packages_of_its_own() -> None:
    installs = [s.get("name", "?") for s in _steps() if "pip install" in str(s.get("run", ""))]
    assert not installs, f"the suite environment is the only install; these steps add their own: {installs}"


def test_the_job_checks_torch_against_the_declared_pin() -> None:
    runs = "\n".join(str(s.get("run", "")) for s in _steps())
    assert "constraints/shared.txt" in runs and "import torch" in runs
