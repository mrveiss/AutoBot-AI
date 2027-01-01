# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cache scripts empty only the Redis databases that hold caches (#23855).

They named databases 2, 4 and 5 themselves; 2 and 4 had become ``prompts`` and ``metrics``. The names now
stand once in ``lib/redis-caches.sh`` and are the ones the cache API may clear (owner decision, #19365).
The library runs against a stand-in ``redis-cli`` that only records its arguments; the scripts run on
planted folders, never on the real ``/tmp`` or home folder.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.redis_management.types import DECLARED_DATABASES
from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()
_SCRIPTS = _ROOT / "autobot-infrastructure" / "shared" / "scripts"
_LIB = _SCRIPTS / "lib" / "redis-caches.sh"
_CACHE_API = _ROOT / "autobot-backend" / "api" / "cache_redis_databases.py"
_FLUSH = re.compile(r"\bFLUSH(?:DB|ALL)\b", re.I)
_BASH = shutil.which("bash")
_HOST = "redis.example"
_PORT = "6390"
_CACHE_SCRIPTS = ("clear-all-caches.sh", "clear-backend-cache.sh", "clear-system-cache.sh")


def _clearable() -> list[str]:
    for node in parse_cache.parse(_CACHE_API.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_CLEARABLE_DATABASE_NAMES":
            return list(ast.literal_eval(node.value))
    raise AssertionError("_CLEARABLE_DATABASE_NAMES moved")


def test_the_scripts_clear_what_the_cache_api_may_clear() -> None:
    (names,) = re.findall(r'^AUTOBOT_REDIS_CACHE_NAMES="([^"]+)"$', _LIB.read_text(encoding="utf-8"), re.M)
    assert names.split() == _clearable()


def _flushing(scripts: list[Path]) -> list[Path]:
    return [p for p in scripts if _FLUSH.search(p.read_text(encoding="utf-8", errors="replace"))]


def test_only_the_library_flushes_a_database() -> None:
    scripts = [_ROOT / rel for rel in tracked_paths(_ROOT, "autobot-infrastructure/shared/scripts/*.sh")]
    assert len(scripts) >= 60, "the scan did not reach the script tree"
    assert _flushing(scripts) == [_LIB]


def test_a_script_that_flushes_by_itself_is_seen(tmp_path: Path) -> None:
    script = tmp_path / "x.sh"
    script.write_text("redis-cli -n 2 flushdb\n", encoding="utf-8")
    assert _flushing([script]) == [script]


def _top_level_locals(text: str) -> list[int]:
    """Lines using ``local`` outside a ``name() { ... }`` whose braces stand at the start of a line."""
    inside, found = False, []
    for number, line in enumerate(text.splitlines(), 1):
        if re.match(r"\w+\(\) *\{", line):
            inside = True
        elif line == "}":
            inside = False
        elif not inside and re.match(r"\s*local\s", line):
            found.append(number)
    return found


@pytest.mark.parametrize("name", _CACHE_SCRIPTS)
def test_no_cache_script_stops_at_a_local_outside_a_function(name: str) -> None:
    """Under ``set -e`` that ends the script, which is why ``clear-all-caches.sh`` never got to its later steps."""
    assert _top_level_locals((_SCRIPTS / "cache" / name).read_text(encoding="utf-8")) == []


def test_a_local_outside_a_function_is_seen() -> None:
    assert _top_level_locals("f() {\n    local a\n}\nif x; then\n    local b\nfi\n") == [5]


def _data_prunes(text: str) -> set[str]:
    """The kinds a script prunes that can hold data; unused images and the build cache cannot."""
    return set(re.findall(r"docker (\w+) prune", text)) - {"image", "builder"}


@pytest.mark.parametrize("name", _CACHE_SCRIPTS)
def test_no_cache_script_prunes_containers_or_volumes(name: str) -> None:
    """Both can hold data. ``docker system prune`` removes stopped containers too."""
    assert _data_prunes((_SCRIPTS / "cache" / name).read_text(encoding="utf-8")) == set()


@pytest.mark.parametrize("kind", ["system", "container", "volume"])
def test_a_prune_that_can_delete_data_is_seen(kind: str) -> None:
    assert _data_prunes(f'run_command "docker {kind} prune -f" "x"') == {kind}


@pytest.mark.parametrize("kind", ["image", "builder"])
def test_a_prune_of_a_cache_is_accepted(kind: str) -> None:
    assert _data_prunes(f'run_command "docker {kind} prune -f" "x"') == set()


def _clear(tmp_path: Path, reply: str, prelude: str = "", **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    log = tmp_path / "calls"
    log.write_text("", encoding="utf-8")
    stub = tmp_path / "redis-cli"
    stub.write_text(f'#!/bin/sh\necho "$* auth=$REDISCLI_AUTH" >> "{log}"\necho "{reply}"\n', encoding="utf-8")
    stub.chmod(0o755)
    script = f'source "{_SCRIPTS}/lib/ssot-config.sh"; source "{_LIB}"; {prelude} clear_redis_caches'
    clean = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "PROJECT_ROOT": str(tmp_path),
        "AUTOBOT_REDIS_HOST": _HOST,
        "AUTOBOT_REDIS_PORT": _PORT,
    }
    done = subprocess.run(  # noqa: S603 - fixed argv; redis-cli is the stand-in above
        [_BASH, "-c", script], env={**clean, **env}, capture_output=True, text=True, timeout=30
    )
    return done, log.read_text(encoding="utf-8").splitlines()


needs_bash = pytest.mark.skipif(_BASH is None, reason="bash runs the library")


@needs_bash
@pytest.mark.parametrize("host", [_HOST, "other.example"])
def test_the_library_flushes_exactly_the_cache_databases(tmp_path: Path, host: str) -> None:
    done, calls = _clear(tmp_path, "OK", AUTOBOT_REDIS_PASSWORD="", AUTOBOT_REDIS_HOST=host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [f"-h {host} -p {_PORT} -n {DECLARED_DATABASES[name]} FLUSHDB auth=" for name in _clearable()]


@needs_bash
def test_the_password_travels_in_the_environment(tmp_path: Path) -> None:
    _, calls = _clear(tmp_path, "OK", AUTOBOT_REDIS_PASSWORD="sample-value")  # pragma: allowlist secret
    assert calls and all("--user default" in c and c.endswith("FLUSHDB auth=sample-value") for c in calls)


@needs_bash
def test_an_unknown_number_flushes_nothing(tmp_path: Path) -> None:
    """``redis-cli -n ""`` would select database 0, the main data."""
    done, calls = _clear(tmp_path, "OK", prelude="autobot_redis_db() { return 1; };")
    assert calls == [] and done.returncode == 1


@needs_bash
def test_an_unread_number_with_an_override_flushes_nothing(tmp_path: Path) -> None:
    """#24268: a number the shell cannot read refuses every override."""
    table = tmp_path / "redis-databases.yaml"
    table.write_text(
        "redis_databases:\n  main:\n    db: 00\n  cache:\n    db: 5\n  analytics:\n    db: 11\n", encoding="utf-8"
    )
    done, calls = _clear(
        tmp_path,
        "OK",
        prelude=f'_AUTOBOT_REDIS_DATABASES_YAML="{table}";',
        AUTOBOT_REDIS_DB_CACHE="0",
        AUTOBOT_REDIS_PASSWORD="",
    )
    assert calls == [] and done.returncode == 1, done.stdout + done.stderr


@needs_bash
def test_a_refused_flush_is_not_reported_as_cleared(tmp_path: Path) -> None:
    done, _ = _clear(tmp_path, "NOAUTH Authentication required.")
    assert done.returncode == 1 and "✅" not in done.stdout


def _run(script: Path, *options: str, cwd: Path, bin_dir: Path, project: Path) -> subprocess.CompletedProcess:
    """Run a cache script with a home folder of its own and a ``find`` that leaves the real ``/tmp`` alone."""
    bin_dir.mkdir()
    stub = bin_dir / "find"
    stub.write_text(f'#!/bin/sh\n[ "$1" = /tmp ] && exit 0\nexec "{shutil.which("find")}" "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(bin_dir), "PROJECT_ROOT": str(project)}
    return subprocess.run(  # noqa: S603 - fixed argv; a script of this repository on planted folders
        [_BASH, str(script), *options], cwd=cwd, env=env, capture_output=True, encoding="utf-8", timeout=60
    )


def _bytecode(folder: Path) -> Path:
    compiled = folder / "__pycache__" / "x.pyc"
    compiled.parent.mkdir(parents=True)
    compiled.write_text("", encoding="utf-8")
    return compiled


@needs_bash
@pytest.mark.parametrize("is_project", [True, False])
def test_the_backend_script_cleans_the_project_and_not_the_callers_folder(tmp_path: Path, is_project: bool) -> None:
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    in_project, in_elsewhere = _bytecode(project), _bytecode(elsewhere)
    if is_project:
        (project / "autobot-infrastructure").mkdir()
    script = _SCRIPTS / "cache" / "clear-backend-cache.sh"
    done = _run(script, cwd=elsewhere, bin_dir=tmp_path / "bin", project=project)
    assert in_elsewhere.exists()
    assert in_project.exists() is not is_project, done.stdout + done.stderr
    assert (done.returncode == 0) is is_project, done.stdout + done.stderr


@needs_bash
@pytest.mark.parametrize("backend", [None, "exit 1\n", "exit 0\n"], ids=["missing", "failing", "working"])
def test_a_missing_or_failing_step_is_a_failure(tmp_path: Path, backend: str | None) -> None:
    shared = tmp_path / "autobot-infrastructure" / "shared"
    shutil.copytree(_SCRIPTS / "lib", shared / "scripts" / "lib")
    (shared / "config").mkdir()
    shutil.copy(_SCRIPTS.parent / "config" / "redis-databases.yaml", shared / "config")
    cache = shared / "scripts" / "cache"
    cache.mkdir()
    script = Path(shutil.copy(_SCRIPTS / "cache" / "clear-all-caches.sh", cache))
    if backend is not None:
        (cache / "clear-backend-cache.sh").write_text(backend, encoding="utf-8")
    done = _run(script, "--backend-only", "--force", cwd=tmp_path, bin_dir=tmp_path / "bin", project=tmp_path)
    worked = backend == "exit 0\n"
    assert (done.returncode == 0) is worked, done.stdout + done.stderr
    cleared = done.stdout.split("Cleared cache types:")[1]
    assert ("✓ Backend caches" in cleared) is worked


def _backup(tmp_path: Path) -> int:
    text = (_SCRIPTS / "cache" / "clear-system-cache.sh").read_text(encoding="utf-8")
    (function,) = re.findall(r"^backup_once\(\) \{\n.*?^\}$", text, re.M | re.S)
    argv = [_BASH, "-c", f'{function}\nbackup_once "$1" "$2"', "_", str(tmp_path / "conf"), str(tmp_path / "conf.bak")]
    return subprocess.run(argv, capture_output=True, timeout=30).returncode  # noqa: S603 - fixed argv


@needs_bash
def test_a_failed_copy_leaves_no_backup(tmp_path: Path) -> None:
    assert _backup(tmp_path) != 0
    assert list(tmp_path.iterdir()) == []


@needs_bash
def test_a_backup_is_made_once(tmp_path: Path) -> None:
    conf, saved = tmp_path / "conf", tmp_path / "conf.bak"
    for content in ("first", "second"):
        conf.write_text(content, encoding="utf-8")
        assert _backup(tmp_path) == 0
    assert saved.read_text(encoding="utf-8") == "first"
    assert sorted(tmp_path.iterdir()) == [conf, saved]
