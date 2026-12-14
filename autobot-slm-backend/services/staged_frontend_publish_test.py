# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A frontend role's post-sync command builds through the staged publish helper (#15889)."""

from pathlib import Path

from services.deploy_artifacts import STAGED_PUBLISH_HELPER, staged_frontend_publish

_BASE = "/base"


def _ancestor_holding(rel: str) -> Path:
    return next(p for p in Path(__file__).resolve().parents if (p / rel).is_file())


def test_the_slm_frontend_keeps_the_helper_default_build_script() -> None:
    cmd = staged_frontend_publish(_BASE, "autobot-slm-frontend")

    assert cmd == f"cd /base/autobot-slm-frontend && npm install && bash /base/code_source/{STAGED_PUBLISH_HELPER}"
    assert "SLM_FRONTEND_BUILD_SCRIPT" not in cmd, "the SLM frontend builds with the helper's build:slm default"


def test_the_user_frontend_names_its_own_build_script() -> None:
    cmd = staged_frontend_publish(_BASE, "autobot-frontend", "build")

    assert cmd.startswith("cd /base/autobot-frontend && npm install && SLM_FRONTEND_BUILD_SCRIPT=build bash ")
    assert "npm run build" not in cmd, "a bare npm build writes the unserved default dist/"


def test_the_helper_the_command_runs_exists_in_the_repo() -> None:
    assert (_ancestor_holding(STAGED_PUBLISH_HELPER) / STAGED_PUBLISH_HELPER).stat().st_size > 0


def test_the_roles_api_classifies_the_command_as_a_build() -> None:
    """api/roles.py names the helper in its build pattern; the two must agree on its file name."""
    roles_py = _ancestor_holding("api/roles.py") / "api" / "roles.py"

    assert Path(STAGED_PUBLISH_HELPER).stem in roles_py.read_text(encoding="utf-8")
