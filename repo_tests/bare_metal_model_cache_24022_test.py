# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The bare-metal backend unit may write the model cache it loads from, and says when it cannot (#24022)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_LIB = repo_root() / "autobot-infrastructure/shared/scripts/lib/model-cache.sh"


def _run(tmp_path: Path, env_text: str = "", *, service: str = "backend", install_fails: bool = False):
    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    stubs = [
        'log_error() { echo "ERROR $*"; }',
        f'getent() {{ echo "autobot:x:1:1::{tmp_path}/home:/bin/sh"; }}',
        "install() { return 1; }" if install_fails else 'install() { mkdir -p "${@: -1}"; }',
        f'AUTOBOT_USER=autobot AUTOBOT_GROUP=autobot INSTALL_DIR="{tmp_path}"',
    ]
    script = "\n".join(["set -euo pipefail", *stubs, f'source "{_LIB}"', f"model_cache_write_path {service}"])
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)


def test_the_cache_in_the_home_folder_is_created_and_listed(tmp_path: Path) -> None:
    out = _run(tmp_path)
    cache = tmp_path / "home/.cache/huggingface"
    assert (out.returncode, out.stdout) == (0, f' "-{cache}"')
    assert cache.is_dir()


@pytest.mark.parametrize("name", ["HF_HOME", "HF_HUB_CACHE"])
def test_a_cache_named_in_the_env_file_is_the_one_listed(tmp_path: Path, name: str) -> None:
    cache = tmp_path / "other place" / "models"
    out = _run(tmp_path, f'{name}="{cache}"\n')
    assert (out.returncode, out.stdout) == (0, f' "-{cache}"')


@pytest.mark.parametrize("line", ["{0}  ", "{0}\t", "{0}\r", '"{0}"\r', '"{0}" \t', "'{0} '\r"])
def test_trailing_blanks_and_a_carriage_return_are_not_part_of_the_path(tmp_path: Path, line: str) -> None:
    cache = tmp_path / "models"
    out = _run(tmp_path, f"HF_HOME={line.format(cache)}\n")
    assert (out.returncode, out.stdout) == (0, f' "-{cache}"')


def test_a_folder_that_cannot_be_created_fails_the_install(tmp_path: Path) -> None:
    out = _run(tmp_path, install_fails=True)
    assert out.returncode == 1 and "could not create" in out.stderr


def test_other_services_get_no_path(tmp_path: Path) -> None:
    out = _run(tmp_path, service="slm")
    assert (out.returncode, out.stdout) == (0, "")
