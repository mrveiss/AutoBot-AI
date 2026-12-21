# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The infrastructure scripts share one repo-root ``sys.path`` bootstrap (#22566).

``repo_root_bootstrap`` is the one copy; a script in the directory that re-adds its own
``sys.path.insert(0, <repo root>)`` block fails here. The three scripts that carried the copy are
pinned by name, and the directory sweep catches the same shape in any other top-level script.
"""

from __future__ import annotations

import ast
import subprocess
import sys

import pytest
from repo_tests._paths import repo_root

_SCRIPTS = repo_root() / "autobot-infrastructure/shared/scripts"
_HELPER = "repo_root_bootstrap.py"
_USERS = ("deployment_registry.py", "deployment_rollback.py", "secrets_manager.py")


def _own_root_bootstraps(source: str) -> list[int]:
    """Lines of a module-level ``_REPO_ROOT`` / ``REPO_ROOT`` assignment that climbs from ``__file__``."""
    hits = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in ("_REPO_ROOT", "REPO_ROOT") for t in node.targets
        ):
            if "__file__" in ast.unparse(node.value):
                hits.append(node.lineno)
    return hits


# Scripts that still carry their own copy when #22566 landed. Shrink-only: convert one to
# `import repo_root_bootstrap` and delete its line; a new name here is refused by review and by the
# stale-entry check below.
_FROZEN_COPIES = frozenset(
    {
        "apply_memory_optimizations.py",
        "automated_testing_procedure.py",
        "comprehensive_log_aggregator.py",
        "diagnose_backend.py",
        "generate-env-files.py",
        "identity_config_utility.py",
        "kb_dimension_utility.py",
        "kb_wipe_cli.py",
        "migrate_redis_databases.py",
        "monitoring_system.py",
        "performance_dashboard.py",
        "post_install_self_check.py",
        "profile_api_endpoints.py",
        "profile_backend.py",
        "profile_startup.py",
        "seq_log_forwarder.py",
        "startup_coordinator.py",
        "startup_timing_analysis.py",
        "test_configuration.py",
        "test_llm_awareness.py",
        "test_long_running_operations.py",
        "test_phase2_migration.py",
        "test_phase5_cleanup.py",
        "test_real_startup.py",
        "trace_backend.py",
        "validate-env-files.py",
        "validate_configuration.py",
        "validate_timeout_config.py",
        "validation_dashboard_generator.py",
        "verify_knowledge_consistency.py",
    }
)


def test_helper_puts_the_repo_root_on_sys_path_idempotently():
    code = (
        "import sys; sys.path[:] = [p for p in sys.path if p != %r]; "
        "import repo_root_bootstrap as b, importlib; importlib.reload(b); "
        "assert sys.path.count(str(b.REPO_ROOT)) == 1; "
        "from autobot_shared.script_output import print_step"
    ) % str(repo_root())
    result = subprocess.run([sys.executable, "-c", code], cwd=_SCRIPTS, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", _USERS)
def test_scripts_use_the_helper_not_their_own_copy(name):
    source = (_SCRIPTS / name).read_text(encoding="utf-8")
    assert "import repo_root_bootstrap" in source
    assert _own_root_bootstraps(source) == []


def _offenders() -> set[str]:
    return {
        p.name
        for p in _SCRIPTS.glob("*.py")
        if p.name != _HELPER and _own_root_bootstraps(p.read_text(encoding="utf-8"))
    }


def test_no_new_script_carries_its_own_copy():
    new = _offenders() - _FROZEN_COPIES
    assert not new, f"use `import repo_root_bootstrap` instead of a private repo-root bootstrap: {sorted(new)}"


def test_frozen_copies_only_shrink():
    stale = _FROZEN_COPIES - _offenders()
    assert not stale, f"converted already; delete from _FROZEN_COPIES: {sorted(stale)}"


def test_the_guard_detects_a_planted_copy():
    planted = "import sys\nfrom pathlib import Path\n_REPO_ROOT = Path(__file__).resolve().parents[3]\n"
    assert _own_root_bootstraps(planted) == [3]
