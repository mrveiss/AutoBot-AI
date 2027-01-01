# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The frontend cache script clears its own folder and keeps the build that nginx serves (#23868).

It worked on the caller's folder, deleted ``dist`` without building it again, and deleted the lock file with
``--full``. Copies of the scripts run here on planted folders, with an ``npm`` that only records its arguments.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SHARED = Path("autobot-infrastructure") / "shared"
_BASH = shutil.which("bash")
_KEPT = ("dist/index.html", "package-lock.json", "src/main.ts", "node_modules/vue/package.json")
_CACHES = ("node_modules/.vite/x", "node_modules/.cache/x", ".vite/x", "coverage/x")

pytestmark = pytest.mark.skipif(_BASH is None, reason="bash runs the scripts")


def _plant(folder: Path) -> Path:
    for name in (*_KEPT, *_CACHES):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(name, encoding="utf-8")
    return folder


def _left(folder: Path, names: tuple[str, ...]) -> list[str]:
    return [name for name in names if (folder / name).is_file()]


@pytest.fixture
def frontend(tmp_path: Path) -> Path:
    folder = _plant(tmp_path / "project" / "autobot-frontend")
    shutil.copy(_ROOT / "autobot-frontend" / "clear-cache.sh", folder)
    return folder


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    return _plant(tmp_path / "elsewhere")


def _run(script: Path, *options: str, cwd: Path, npm_exit: int = 0) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run *script* from *cwd*; also returns what ``npm`` was asked, with the folder it was asked in."""
    bin_dir = cwd.parent / "bin"
    bin_dir.mkdir()
    log = bin_dir / "calls"
    stub = bin_dir / "npm"
    stub.write_text(f'#!/bin/sh\necho "$PWD: $*" >> "{log}"\nexit {npm_exit}\n', encoding="utf-8")
    stub.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(bin_dir)}
    done = subprocess.run(  # noqa: S603 - fixed argv; a copy of a script of this repository on planted folders
        [_BASH, str(script), *options], cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=60
    )
    return done, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.mark.parametrize(("options", "asked"), [((), ["cache"]), (("--full",), ["cache", "ci"])], ids=["quick", "full"])
def test_it_clears_its_own_folder_and_keeps_the_build_and_the_lock(
    frontend: Path, elsewhere: Path, options: tuple[str, ...], asked: list[str]
) -> None:
    done, calls = _run(frontend / "clear-cache.sh", *options, cwd=elsewhere)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _left(frontend, _CACHES) == []
    assert _left(frontend, _KEPT) == list(_KEPT)
    assert _left(elsewhere, (*_KEPT, *_CACHES)) == [*_KEPT, *_CACHES], "it touched the caller's folder"
    assert [call.split(": ")[1].split()[0] for call in calls] == asked, "only npm ci keeps to the lock file"
    assert {Path(call.split(": ")[0]).resolve() for call in calls} == {frontend.resolve()}


def test_a_failed_install_is_a_failure(frontend: Path, elsewhere: Path) -> None:
    done, _ = _run(frontend / "clear-cache.sh", "--full", cwd=elsewhere, npm_exit=1)
    assert done.returncode == 1 and "COMPLETED" not in done.stdout


def test_a_folder_that_is_not_the_frontend_is_left_alone(frontend: Path, elsewhere: Path) -> None:
    (frontend / "package-lock.json").unlink()
    done, calls = _run(frontend / "clear-cache.sh", cwd=elsewhere)
    assert done.returncode == 1 and calls == []
    assert _left(frontend, _CACHES) == list(_CACHES)


def test_an_unknown_option_clears_nothing(frontend: Path, elsewhere: Path) -> None:
    done, calls = _run(frontend / "clear-cache.sh", "--ful", cwd=elsewhere)
    assert done.returncode == 1 and calls == []
    assert _left(frontend, _CACHES) == list(_CACHES)


def test_the_master_script_finds_it_from_any_folder(frontend: Path, elsewhere: Path) -> None:
    shared = frontend.parent / _SHARED
    (frontend.parent / ".env").touch()  # how lib/ssot-config.sh recognises the project folder
    shutil.copytree(_ROOT / _SHARED / "scripts" / "lib", shared / "scripts" / "lib")
    (shared / "config").mkdir()
    shutil.copy(_ROOT / _SHARED / "config" / "redis-databases.yaml", shared / "config")
    (shared / "scripts" / "cache").mkdir()
    script = shutil.copy(_ROOT / _SHARED / "scripts" / "cache" / "clear-all-caches.sh", shared / "scripts" / "cache")
    done, calls = _run(Path(script), "--frontend-only", "--force", cwd=elsewhere)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "✓ Frontend caches" in done.stdout.split("Cleared cache types:")[1]
    assert len(calls) == 1 and _left(frontend, _CACHES) == []
