# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``resolve_openapi_typescript`` uses the checkout's tool, else installs the lockfile once into a cache (#22937).

``npm`` is a fake script that logs its argv and creates the tool, so nothing is downloaded or installed.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404  # fixed argv, no shell
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_RESOLVER = repo_root() / "scripts/lib/hook-node.sh"
_TOOL = "node_modules/.bin/openapi-typescript"
_FAKE_NPM = f"""#!/usr/bin/env bash
echo "$*" >> "$FAKE_NPM_LOG"
[ -z "${{FAKE_NPM_FAIL:-}}" ] && [ -f ../libs/kit/package.json ] || exit 1
mkdir -p node_modules/.bin && : > {_TOOL} && chmod +x {_TOOL}
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "repo"
    (root / "front").mkdir(parents=True)
    (root / "libs/kit").mkdir(parents=True)
    (root / "libs/kit/package.json").write_text("{}", encoding="utf-8")
    (root / "front/package.json").write_text("{}", encoding="utf-8")
    lock = {"packages": {"node_modules/kit": {"resolved": "../libs/kit", "link": True}}}
    (root / "front/package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    (bin_dir := tmp_path / "bin").mkdir()
    (npm := bin_dir / "npm").write_text(_FAKE_NPM, encoding="utf-8")
    npm.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "FAKE_NPM_LOG": str(tmp_path / "npm.log"),
        "ROOT": str(root),
        "PY": sys.executable,
    }


def _resolve(env: dict[str, str], **extra: str) -> subprocess.CompletedProcess[str]:
    cmd = f'. "{_RESOLVER}"; resolve_openapi_typescript "$ROOT" front "$PY"'
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", cmd], capture_output=True, text=True, env={**env, **extra}, check=False
    )


def _installs(env: dict[str, str]) -> list[str]:
    log = Path(env["FAKE_NPM_LOG"])
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_the_checkouts_own_tool_is_used_as_is(env: dict[str, str]) -> None:
    tool = Path(env["ROOT"]) / "front" / _TOOL
    tool.parent.mkdir(parents=True)
    tool.write_text("", encoding="utf-8")
    os.chmod(tool, 0o755)
    done = _resolve(env)
    assert done.returncode == 0 and done.stdout == str(tool), done.stderr
    assert not _installs(env)


def test_a_missing_tool_is_installed_once_outside_the_checkout(env: dict[str, str]) -> None:
    first = _resolve(env)
    assert first.returncode == 0, first.stderr
    assert first.stdout.startswith(env["XDG_CACHE_HOME"]) and first.stdout.endswith(_TOOL)
    assert _resolve(env).stdout == first.stdout
    assert _installs(env) == ["ci --ignore-scripts --no-audit --no-fund"], "a cache hit must install nothing"
    assert not (Path(env["ROOT"]) / "front/node_modules").exists()


def test_a_failing_install_publishes_nothing(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_NPM_FAIL="1")
    assert done.returncode != 0 and done.stdout == ""
    assert not list((Path(env["XDG_CACHE_HOME"]) / "autobot/hook-node").iterdir())
