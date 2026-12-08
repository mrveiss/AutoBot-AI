# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every CI download is cached by content, and the self-hosted host's disk is the main cache (#22924, #19308).

Pins: no whole-pip-directory Actions cache anywhere under .github; the apt archive key carries the image and a
hash of the package list, never the run; a self-hosted runner points PIP_CACHE_DIR / npm_config_cache /
PRE_COMMIT_HOME / promtool at host directories and skips the matching Actions cache. Each guard asserts its
population is non-empty before it asserts zero violations (MEASUREMENT_DISCIPLINE.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404  # runs the repo's own bash script
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_GITHUB = _ROOT / ".github"
_SCRIPT = _ROOT / "scripts/ci/host_venv_cache.sh"
_BASH = shutil.which("bash")
_ON_HOST = "runner.environment == 'self-hosted'"
_OFF_HOST = "runner.environment != 'self-hosted'"
_YAML_FILES = sorted([*_GITHUB.rglob("*.yml"), *_GITHUB.rglob("*.yaml")])


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _steps(rel: str, job: str | None = None) -> list:
    doc = yaml.safe_load(_text(rel))
    return doc["jobs"][job]["steps"] if job else doc["runs"]["steps"]


def _step(steps: list, name: str) -> dict:
    (found,) = [s for s in steps if s.get("name") == name]
    return found


def test_no_setup_python_caches_the_whole_pip_directory() -> None:
    setups = []
    offenders = []
    for path in _YAML_FILES:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "actions/setup-python@" in line:
                setups.append(path)
            if re.match(r"^\s*cache:\s*['\"]?pip['\"]?\s*(#.*)?$", line):
                offenders.append(f"{path.relative_to(_ROOT)}:{lineno}")
    assert len(setups) >= 15, "the population (setup-python call sites) must not read as empty"
    assert offenders == [], f"a whole-pip-directory Actions cache is a 3.4 GB entry (#19308): {offenders}"


def test_the_deployment_check_job_installs_without_a_pip_cache() -> None:
    steps = _steps(".github/workflows/ci.yml", "deployment-check")
    setups = [s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python@")]
    assert setups, "deployment-check must still set Python up"
    assert all("cache" not in s.get("with", {}) for s in setups)


def test_the_shared_python_action_has_no_pip_actions_cache_and_uses_the_host_cache() -> None:
    rel = ".github/actions/setup-python-ci/action.yml"
    steps = _steps(rel)
    assert [s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python@")]
    assert not [s for s in steps if str(s.get("uses", "")).startswith("actions/cache@")]
    host = _step(steps, "Host pip download cache (self-hosted)")
    assert host["if"] == _ON_HOST and "host_venv_cache.sh" in host["run"] and "pip-cache" in host["run"]


def test_the_apt_archive_key_is_content_addressed_and_saves_nothing_on_a_hit() -> None:
    steps = _steps(".github/workflows/ci.yml", "provision-packages")
    restore = _step(steps, "Restore the apt archive cache (#18102)")
    save = _step(steps, "Save the apt archive cache (#18102)")
    stage = _step(steps, "Stage the apt archive for the cache (#18102)")
    for step in (restore, save):
        key = step["with"]["key"]
        assert "steps.image.outputs.image" in key
        assert "hashFiles('.github/actions/setup-python-suite/action.yml')" in key
        assert "run_id" not in key and "run_attempt" not in key
    assert restore["id"] == "apt-restore"
    for step in (stage, save):
        assert "steps.apt-restore.outputs.cache-hit != 'true'" in step["if"]
        assert "success()" in step["if"] and "always()" not in step["if"]
        assert _OFF_HOST in step["if"]


def test_the_hashed_file_is_the_one_that_names_the_packages() -> None:
    text = _text(".github/actions/setup-python-suite/action.yml")
    installs = re.findall(r"apt-get install [^\n]*", text)
    assert installs, "the population (apt-get install lines) must not read as empty"
    assert all("ffmpeg" in line or "tesseract-ocr" in line for line in installs)


def _run_script(tmp_path: Path, *args: str) -> tuple:
    files = {name: tmp_path / name for name in ("out", "env", "path")}
    for file in files.values():
        file.write_text("", encoding="utf-8")
    result = subprocess.run(  # nosec B603  # fixed argv: bash and the repo's own script
        [_BASH, str(_SCRIPT), *args],
        env={
            **os.environ,
            "CI_HOST_CACHE_ROOT": str(tmp_path / "cache"),
            "GITHUB_OUTPUT": str(files["out"]),
            "GITHUB_ENV": str(files["env"]),
            "GITHUB_PATH": str(files["path"]),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, *(files[name].read_text(encoding="utf-8") for name in ("out", "env", "path"))


@pytest.mark.parametrize(
    ("command", "variable", "subdir"),
    [
        ("pip-cache", "PIP_CACHE_DIR", "pip"),
        ("npm-cache", "npm_config_cache", "npm"),
        ("pre-commit-cache", "PRE_COMMIT_HOME", "pre-commit"),
    ],
)
def test_the_host_script_points_each_downloader_at_a_persistent_directory(
    tmp_path: Path, command: str, variable: str, subdir: str
) -> None:
    result, _, env, _ = _run_script(tmp_path, command)
    assert result.returncode == 0, result.stderr
    target = (tmp_path / "cache" / subdir).resolve()
    assert env == f"{variable}={target}\n" and target.is_dir()


def test_the_host_tool_dir_is_a_miss_until_the_binary_is_installed(tmp_path: Path) -> None:
    result, out, _, path = _run_script(tmp_path, "tool-dir", "promtool", "3.1.0")
    assert result.returncode == 0, result.stderr
    target = (tmp_path / "cache" / "tools" / "promtool" / "3.1.0").resolve()
    assert f"dir={target}\n" in out and "hit=false\n" in out and path == f"{target}\n"
    (target / "promtool").write_text("#!/bin/sh\n", encoding="utf-8")
    (target / "promtool").chmod(0o755)
    _, out, _, _ = _run_script(tmp_path, "tool-dir", "promtool", "3.1.0")
    assert "hit=true\n" in out


def test_the_host_script_rejects_a_tool_name_that_is_a_path(tmp_path: Path) -> None:
    result, *_ = _run_script(tmp_path, "tool-dir", "../x", "1")
    assert result.returncode == 2


def test_promtool_uses_the_host_directory_on_the_host_and_the_actions_cache_off_it() -> None:
    steps = _steps(".github/workflows/ci.yml", "python-shard")
    host = _step(steps, "Host promtool directory (self-hosted)")
    cache = _step(steps, "Cache promtool")
    # A plain YAML scalar ends at " #", so the step's name is the text before "#13927".
    (install,) = [s for s in steps if str(s.get("name", "")).startswith("Install promtool (Prometheus rule validation")]
    assert host["if"] == _ON_HOST and "tool-dir promtool" in host["run"]
    assert cache["if"] == _OFF_HOST
    assert "promtool-host.outputs.hit != 'true'" in install["if"]
    assert "promtool-cache.outputs.cache-hit != 'true'" in install["if"]
    assert install["env"]["PROMTOOL_HOST_DIR"] == "${{ steps.promtool-host.outputs.dir }}"


def test_pre_commit_environments_use_the_host_directory_on_the_host() -> None:
    steps = _steps(".github/workflows/_gate-precommit.yml", "precommit-config")
    host = _step(steps, "Host pre-commit cache (self-hosted)")
    assert host["if"] == _ON_HOST and "pre-commit-cache" in host["run"]
    assert _step(steps, "Cache pre-commit hook environments")["if"] == _OFF_HOST


def test_the_frontend_toolchain_uses_the_host_npm_cache_on_the_host() -> None:
    steps = _steps(".github/actions/setup-frontend/action.yml")
    host = _step(steps, "Host npm cache (self-hosted)")
    assert host["if"] == _ON_HOST and "npm-cache" in host["run"]
    node = _step(steps, "Setup Node.js")
    assert node["with"]["cache"] == "${{ runner.environment == 'self-hosted' && '' || 'npm' }}"
