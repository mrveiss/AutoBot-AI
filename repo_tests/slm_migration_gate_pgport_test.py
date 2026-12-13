# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every psql step of the SLM migration gate reads the mapped service port, never a fixed 5432 (#22946)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_WORKFLOW = Path(".github/workflows/slm-migration-gate.yml")
_MAPPED = "${{ job.services.postgres.ports['5432'] }}"


def _steps() -> list[dict]:
    doc = yaml.safe_load((repo_root() / _WORKFLOW).read_text(encoding="utf-8"))
    return doc["jobs"]["slm-migration-matrix"]["steps"]


def test_the_database_bootstrap_step_sets_pgport_from_the_service_mapping():
    step = next(s for s in _steps() if s.get("name", "").startswith("Create slm and slm_users databases"))
    assert step.get("env", {}).get("PGPORT") == _MAPPED


@pytest.mark.parametrize("step", [s for s in _steps() if "psql" in s.get("run", "")], ids=lambda s: s.get("name", "?"))
def test_every_psql_step_has_pgport_from_the_service_mapping(step):
    assert step.get("env", {}).get("PGPORT") == _MAPPED, step.get("name")
