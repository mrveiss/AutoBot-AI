# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cache scripts empty only the Redis databases that hold caches (#23855).

They named databases 2, 4 and 5 themselves; 2 and 4 had become ``prompts`` and ``metrics``. The names now
stand once in ``lib/redis-caches.sh`` and are the ones the cache API may clear (owner decision, #19365).
The last tests run that library against a stand-in ``redis-cli`` that only records its arguments.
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

_ROOT = repo_root()
_SCRIPTS = _ROOT / "autobot-infrastructure" / "shared" / "scripts"
_LIB = _SCRIPTS / "lib" / "redis-caches.sh"
_CACHE_API = _ROOT / "autobot-backend" / "api" / "cache_redis_databases.py"
_FLUSH = re.compile(r"\bFLUSH(?:DB|ALL)\b", re.I)
_BASH = shutil.which("bash")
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


def _shell_scripts(root: Path) -> list[Path]:
    return sorted(root.glob("autobot-infrastructure/shared/scripts/**/*.sh"))


def _flushing(root: Path) -> list[str]:
    paths = [p for p in _shell_scripts(root) if _FLUSH.search(p.read_text(encoding="utf-8", errors="replace"))]
    return [p.relative_to(root).as_posix() for p in paths]


def test_only_the_library_flushes_a_database() -> None:
    assert len(_shell_scripts(_ROOT)) >= 60, "the scan did not reach the script tree"
    assert _flushing(_ROOT) == ["autobot-infrastructure/shared/scripts/lib/redis-caches.sh"]


def test_a_script_that_flushes_by_itself_is_seen(tmp_path: Path) -> None:
    script = tmp_path / _SCRIPTS.relative_to(_ROOT) / "cache" / "x.sh"
    script.parent.mkdir(parents=True)
    script.write_text("redis-cli -n 2 flushdb\n", encoding="utf-8")
    assert _flushing(tmp_path) == ["autobot-infrastructure/shared/scripts/cache/x.sh"]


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


@pytest.mark.parametrize("name", _CACHE_SCRIPTS)
def test_no_cache_script_prunes_containers_or_volumes(name: str) -> None:
    """Both can hold data. ``docker system prune`` removes stopped containers too."""
    text = (_SCRIPTS / "cache" / name).read_text(encoding="utf-8")
    assert set(re.findall(r"docker (\w+) prune", text)) <= {"image", "builder"}


def _clear(tmp_path: Path, reply: str, prelude: str = "", **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    log = tmp_path / "calls"
    log.write_text("", encoding="utf-8")
    stub = tmp_path / "redis-cli"
    stub.write_text(f'#!/bin/sh\necho "$* auth=$REDISCLI_AUTH" >> "{log}"\necho "{reply}"\n', encoding="utf-8")
    stub.chmod(0o755)
    script = f'source "{_SCRIPTS}/lib/ssot-config.sh"; source "{_LIB}"; {prelude} clear_redis_caches'
    clean = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "PROJECT_ROOT": str(tmp_path), "AUTOBOT_REDIS_PORT": _PORT}
    done = subprocess.run(  # noqa: S603 - fixed argv; redis-cli is the stand-in above
        [_BASH, "-c", script], env={**clean, **env}, capture_output=True, text=True, timeout=30
    )
    return done, log.read_text(encoding="utf-8").splitlines()


needs_bash = pytest.mark.skipif(_BASH is None, reason="bash runs the library")


@needs_bash
def test_the_library_flushes_exactly_the_cache_databases(tmp_path: Path) -> None:
    done, calls = _clear(tmp_path, "OK", AUTOBOT_REDIS_PASSWORD="")
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [f"-p {_PORT} -n {DECLARED_DATABASES[name]} FLUSHDB auth=" for name in _clearable()]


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
def test_a_refused_flush_is_not_reported_as_cleared(tmp_path: Path) -> None:
    done, _ = _clear(tmp_path, "NOAUTH Authentication required.")
    assert done.returncode == 1 and "✅" not in done.stdout
