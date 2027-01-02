# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``reach_scope_claim_17844_test`` passes when it is the only file collected (#19022).

It compares the live reach registry with a hand-written record. The registry fills as guard modules are imported,
so it once passed in the full suite and failed in a smaller selection. It now imports every guard itself; only a
session that collects nothing else shows that, so this runs that session as a child pytest.
"""

from __future__ import annotations

import os
import sys

from repo_tests._hang_guard import run_guarded
from repo_tests._paths import repo_root

_FILE = "repo_tests/reach_scope_claim_17844_test.py"


def _child_env() -> dict:
    """This environment without the outer run's pytest options, which would change what the child collects."""
    return {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS" and not k.startswith("PYTEST_XDIST")}


def test_the_scope_claim_check_passes_when_collected_alone() -> None:
    result = run_guarded(
        [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", "-p", "no:randomly", _FILE],
        cwd=repo_root(),
        env=_child_env(),
    )
    output = result.stdout + result.stderr

    assert result.returncode == 0, output[-4000:]
    # Ran, not skipped or deselected: a child that collected nothing proves nothing.
    assert "::test_every_scoped_declaration_claims_the_roots_recorded_here PASSED" in output, output[-4000:]
