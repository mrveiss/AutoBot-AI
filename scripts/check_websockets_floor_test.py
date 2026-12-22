# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the websockets>=17.4 floor guard (#23520).

The guard fails fast (exit 1, clear message) when the shared websockets
constraint admits a release below the security fix. Exercised as a subprocess
to mirror the CI invocation.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("packaging")

_SCRIPT = Path(__file__).resolve().parent / "check_websockets_floor.py"

_GOOD = "langgraph>=1.2.7,<2.0.0\nwebsockets>=17.4,<18\n"
_BAD = "langgraph>=1.2.7,<2.0.0\nwebsockets>=15.0,<16\n"
_EXCLUSION = "langgraph>=1.2.7,<2.0.0\nwebsockets>=17.0,<18,!=17.3\n"
_MISSING_WS = "langgraph>=1.2.7,<2.0.0\n"


def _run(tmp_path: Path, requirements_body: str) -> subprocess.CompletedProcess:
    backend = tmp_path / "constraints"
    backend.mkdir(parents=True, exist_ok=True)
    (backend / "shared.txt").write_text(requirements_body, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(_SCRIPT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )


def test_compliant_pin_passes(tmp_path: Path) -> None:
    res = _run(tmp_path, _GOOD)
    assert res.returncode == 0, res.stderr
    assert "floor held" in res.stdout


def test_vulnerable_range_fails_with_clear_message(tmp_path: Path) -> None:
    res = _run(tmp_path, _BAD)
    assert res.returncode == 1
    assert "advisory fixed in 17.4" in res.stderr


def test_an_exclusion_range_that_still_admits_an_older_release_fails(tmp_path: Path) -> None:
    """#23538 review: four sampled versions all missed ``>=17.0,!=17.3``, which admits every 17.x below the fix but 17.3."""
    res = _run(tmp_path, _EXCLUSION)
    assert res.returncode == 1
    assert "admits 17.0.0 and" in res.stderr  # contrast: the compliant ``>=17.4,<18`` range passes above


def test_missing_websockets_pin_fails(tmp_path: Path) -> None:
    res = _run(tmp_path, _MISSING_WS)
    assert res.returncode == 1
    assert "no explicit 'websockets' requirement" in res.stderr


def test_repo_backend_requirements_currently_compliant() -> None:
    """The live constraints/shared.txt must satisfy the guard."""
    repo_root = _SCRIPT.resolve().parents[1]
    res = subprocess.run([sys.executable, str(_SCRIPT)], cwd=repo_root, capture_output=True, text=True)
    assert res.returncode == 0, f"live requirements violate the websockets floor:\n{res.stderr}"
