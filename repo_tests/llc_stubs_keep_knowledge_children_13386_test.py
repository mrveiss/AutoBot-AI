# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The ``llc/tests`` stubs must leave ``knowledge`` usable for tests collected after them (#13386).

``llc/tests/conftest.py`` swaps a stand-in ``knowledge`` package in and out. When the swap back left the real
package without its already-imported children, the cognifier tests were red after ``llc/tests`` and green alone.
Only one session holding both directories shows it, so this runs that session as a child pytest.
"""

from __future__ import annotations

import os
import subprocess
import sys

from repo_tests._paths import repo_root

_TIMEOUT = 300

# The order matters: the llc file first, then the directory outside it that imports through ``knowledge``.
_FILES = (
    "autobot-backend/llc/tests/test_heartbeat_context.py",
    "autobot-backend/knowledge/pipeline/cognifiers/cognifiers_test.py",
)


def _child_env() -> dict:
    """This environment without the outer run's pytest options, plus the throwaway keys the backend needs."""
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS" and not k.startswith("PYTEST_XDIST")}
    env.setdefault("SLM_SECRET_KEY", "throwaway")
    env.setdefault("SLM_ENCRYPTION_KEY", "x")
    return env


def test_cognifiers_pass_in_the_same_session_as_llc_tests() -> None:
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:randomly", *_FILES],
        cwd=repo_root(),
        env=_child_env(),
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
    )
    output = result.stdout + result.stderr

    assert result.returncode == 0, output[-4000:]
    # Ran, not skipped or deselected: a child that collected nothing proves nothing.
    assert "::TestContextGeneratorEnabled::test_enriches_chunks PASSED" in output, output[-4000:]
