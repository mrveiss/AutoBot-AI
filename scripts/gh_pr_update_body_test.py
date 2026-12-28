# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``scripts/gh-pr-update-body.sh`` succeeds only when the body it sent is the one stored (#14493)."""

from __future__ import annotations

import os
import subprocess  # nosec B404  # runs the script against a stand-in for gh
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent / "gh-pr-update-body.sh"
# Stands in for gh: a PATCH stores the body unless KEEP is set, any other call prints what is stored.
_GH = """#!/usr/bin/env bash
if [[ "$*" == *PATCH* ]]; then
    [[ -n "${KEEP:-}" ]] && exit 0
    for argument in "$@"; do
        [[ "$argument" == body=* ]] && printf '%s' "${argument#body=}" | sed 's/$/\\r/' > "$STORE"
    done
    exit 0
else
    cat "$STORE"
fi
"""


def _run(tmp_path: Path, body: str, **extra: str) -> subprocess.CompletedProcess[str]:
    gh = tmp_path / "gh"
    gh.write_text(_GH, encoding="utf-8")
    gh.chmod(0o755)
    store = tmp_path / "stored"
    store.write_text("the old body", encoding="utf-8")
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "STORE": str(store), **extra}
    command = ["bash", str(_SCRIPT), "7", body]
    return subprocess.run(command, env=env, capture_output=True, text=True, check=False)  # nosec B603  # fixed argv


@pytest.mark.parametrize("body", ["one line", "## Heading\n\ntwo lines\n", "ends in empty lines\n\n\n"])
def test_a_stored_body_is_a_success(tmp_path, body) -> None:
    done = _run(tmp_path, body)
    assert done.returncode == 0, done.stderr


def test_trailing_newlines_do_not_count(tmp_path) -> None:
    assert _run(tmp_path, "the old body\n\n", KEEP="1").returncode == 0


@pytest.mark.parametrize("body", ["the new body", "the old\r body"])
def test_an_update_that_changed_nothing_is_a_failure(tmp_path, body) -> None:
    """The defect: the call exits 0 and the body is still the old one."""
    done = _run(tmp_path, body, KEEP="1")
    assert done.returncode == 1
    assert "not the one that was sent" in done.stderr
