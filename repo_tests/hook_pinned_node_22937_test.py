# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``resolve_openapi_typescript`` uses the checkout's tool, else installs the lockfile once into a cache (#22937).

``npm`` is a fake script that logs its argv and creates the tool, so nothing is downloaded or installed.
"""

from __future__ import annotations

import fcntl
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


def _lock(root: Path, linked: str) -> None:
    packages = {"node_modules/kit": {"resolved": linked, "link": True}}
    packages["node_modules/openapi-typescript"] = {"version": "7.0.0"}
    (root / "front/package-lock.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")


def _checkout_tool(env: dict[str, str], version: str) -> Path:
    """An installed openapi-typescript of *version* in the checkout's node_modules."""
    modules = Path(env["ROOT"]) / "front/node_modules"
    (modules / "openapi-typescript").mkdir(parents=True)
    manifest = json.dumps({"version": version})
    (modules / "openapi-typescript/package.json").write_text(manifest, encoding="utf-8")
    tool = Path(env["ROOT"]) / "front" / _TOOL
    tool.parent.mkdir()
    tool.write_text("", encoding="utf-8")
    os.chmod(tool, 0o755)
    return tool


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "repo"
    (root / "front").mkdir(parents=True)
    (root / "libs/kit").mkdir(parents=True)
    (root / "libs/kit/package.json").write_text("{}", encoding="utf-8")
    (root / "front/package.json").write_text("{}", encoding="utf-8")
    _lock(root, "../libs/kit")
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


def test_the_checkouts_tool_at_the_locked_version_is_used_as_is(env: dict[str, str]) -> None:
    tool = _checkout_tool(env, "7.0.0")
    done = _resolve(env)
    assert done.returncode == 0 and done.stdout == str(tool), done.stderr
    assert not _installs(env)


def test_the_checkouts_tool_at_another_version_is_not_used(env: dict[str, str]) -> None:
    _checkout_tool(env, "6.0.0")
    done = _resolve(env)
    assert done.returncode == 0 and done.stdout.startswith(env["XDG_CACHE_HOME"]), done.stderr
    assert len(_installs(env)) == 1


def test_no_install_refuses_another_version_and_installs_nothing(env: dict[str, str]) -> None:
    """CI passes --no-install (#22926): only the job's own node_modules is accepted."""
    _checkout_tool(env, "6.0.0")
    cmd = f'. "{_RESOLVER}"; resolve_openapi_typescript "$ROOT" front "$PY" --no-install'
    done = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env=env, check=False)  # nosec B603 B607
    assert done.returncode == 1 and done.stdout == "" and "--no-install" in done.stderr, done.stderr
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
    left = [p.name for p in (Path(env["XDG_CACHE_HOME"]) / "autobot/hook-node").iterdir()]
    # The lock file stays: removing it while another resolver waits on it would let two build at once.
    assert [name for name in left if not name.endswith(".lock")] == []


def test_a_cache_entry_without_the_tool_is_replaced(env: dict[str, str]) -> None:
    first = _resolve(env)
    Path(first.stdout).unlink()
    again = _resolve(env)
    assert again.returncode == 0 and again.stdout == first.stdout and Path(again.stdout).exists(), again.stderr
    assert len(_installs(env)) == 2


def test_a_failed_install_names_the_cache_path(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_NPM_FAIL="1")
    assert f"{env['XDG_CACHE_HOME']}/autobot/hook-node/" in done.stderr


def test_a_relative_cache_home_is_ignored(env: dict[str, str]) -> None:
    done = _resolve(env, XDG_CACHE_HOME="relative")
    assert done.returncode == 0 and done.stdout.startswith(f"{env['HOME']}/.cache/"), done.stderr


def test_a_linked_package_outside_the_repository_is_refused(env: dict[str, str]) -> None:
    _lock(Path(env["ROOT"]), "../../elsewhere")
    done = _resolve(env)
    assert done.returncode != 0 and done.stdout == "" and "outside the repository" in done.stderr
    assert not _installs(env)


def test_a_linked_package_that_is_a_symlink_out_of_the_repository_is_refused(env: dict[str, str]) -> None:
    root = Path(env["ROOT"])
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "package.json").write_text("{}", encoding="utf-8")
    (root / "libs/out").symlink_to(outside)
    _lock(root, "../libs/out")
    done = _resolve(env)
    assert done.returncode != 0 and "outside the repository" in done.stderr
    assert not _installs(env)


def test_a_resolver_that_waited_for_the_lock_reuses_the_entry_published_meanwhile(env: dict[str, str]) -> None:
    tool = Path(_resolve(env).stdout)
    entry = tool.parents[3]  # <entry>/front/node_modules/.bin/<tool>
    tool.unlink()
    with open(f"{entry}.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cmd = f'. "{_RESOLVER}"; resolve_openapi_typescript "$ROOT" front "$PY"'
        waiting = subprocess.Popen(  # nosec B603 B607
            ["bash", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
        )
        with pytest.raises(subprocess.TimeoutExpired):
            waiting.wait(timeout=3)
        tool.write_text("", encoding="utf-8")  # the lock holder publishes
        tool.chmod(0o755)
    out, err = waiting.communicate(timeout=30)
    assert waiting.returncode == 0 and out == str(tool), err
    assert len(_installs(env)) == 1, "the waiter must not rebuild a published entry"


def test_pruning_neither_removes_nor_counts_the_lock_files(env: dict[str, str]) -> None:
    cache = Path(env["XDG_CACHE_HOME"]) / "autobot/hook-node"
    for i in range(4):
        (stale := cache / f"stale{i}").mkdir(parents=True)
        os.utime(stale, (old := 1_000_000 + i, old))
        (lock := cache / f"stale{i}.lock").write_text("", encoding="utf-8")
        os.utime(lock, (newer := 2_000_000 + i, newer))
    assert _resolve(env).returncode == 0
    assert all((cache / f"stale{i}.lock").exists() for i in range(4))
    assert [(cache / f"stale{i}").exists() for i in range(4)] == [False, True, True, True]


def test_without_flock_the_build_still_runs_and_says_so(env: dict[str, str]) -> None:
    hide = 'command() { [ "$2" = flock ] && return 1; builtin command "$@"; }'
    cmd = f'. "{_RESOLVER}"; {hide}; resolve_openapi_typescript "$ROOT" front "$PY"'
    done = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env=env, check=False)  # nosec B603 B607
    assert done.returncode == 0 and done.stdout.endswith(_TOOL), done.stderr
    assert "not serialised" in done.stderr
