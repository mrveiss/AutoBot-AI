# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Authlib's httpx client must load on its supported httpx2 path, not the deprecated httpx fallback (#22933)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_authlib_httpx_client_imports_without_a_deprecation_warning():
    result = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", "import authlib.integrations.httpx_client"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
