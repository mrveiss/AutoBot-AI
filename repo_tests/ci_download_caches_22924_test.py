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
# Literal globs on purpose: the tree sweep reads these two and no other (the only workflow and action YAML that
# carries a cache step), and `repo_tests/_glob_declared_uncovered.py` can only record a read it can see (#22948).
# #22975: no GitHub cache upload from the pool, so setup-python/setup-node take `cache:` on hosted runners only; on
# the pool pip/npm reuse their own download cache on the host disk (it persists between jobs there). Both spellings are
# the same "hosted pip cache" site; any other value (or none) is not.
_HOSTED_ONLY_PIP = "${{ runner.environment != 'self-hosted' && 'pip' || '' }}"
_PIP_CACHE_VALUES = ("pip", _HOSTED_ONLY_PIP)
_YAML_FILES = sorted([*_ROOT.glob(".github/workflows/*.yml"), *_ROOT.glob(".github/actions/*/action.yml")])


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _steps(rel: str, job: str | None = None) -> list:
    doc = yaml.safe_load(_text(rel))
    return doc["jobs"][job]["steps"] if job else doc["runs"]["steps"]


def _step(steps: list, name: str) -> dict:
    (found,) = [s for s in steps if s.get("name") == name]
    return found


def _step_lists() -> list:
    """(file name, steps) for every job and composite action under .github."""
    found = []
    for path in _YAML_FILES:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job in (doc.get("jobs") or {}).values():
            found.append((path.name, job.get("steps") or []))
        if isinstance(doc.get("runs"), dict):
            found.append((f"{path.parent.name}/{path.name}", doc["runs"].get("steps") or []))
    return found


def _uses(step: dict, prefix: str) -> bool:
    return str(step.get("uses", "")).startswith(prefix)


def _pip_cached(steps: list) -> bool:
    """A hosted pip download cache: setup-python with cache pip, or setup-python-ci left at its default."""
    for step in steps:
        if _uses(step, "actions/setup-python@") and step.get("with", {}).get("cache") in _PIP_CACHE_VALUES:
            return True
        if _uses(step, "./.github/actions/setup-python-ci"):
            if step.get("with", {}).get("pip-cache") != "false":
                return True
    return False


def _installs_full_requirements(steps: list) -> bool:
    return any(
        _uses(step, "./.github/actions/install-ci-requirements")
        or "pip install -r requirements-ci.txt" in str(step.get("run"))
        for step in steps
    )


def _on_venv_cache(steps: list) -> bool:
    return any(_uses(step, "./.github/actions/setup-python-suite") for step in steps)


def _converted(steps: list) -> bool:
    """A job that takes the content-keyed venv cache without the suite's apt packages."""
    return any(_on_venv_cache([s]) and s.get("with", {}).get("system-packages") == "false" for s in steps)


def test_no_job_that_installs_the_full_requirements_uses_a_pip_directory_cache() -> None:
    full = [(n, st) for n, st in _step_lists() if _installs_full_requirements(st) or _converted(st)]
    assert len(full) >= 12, "the population (jobs installing requirements-ci.txt) must not read as empty"
    assert [name for name, steps in full if _pip_cached(steps)] == [], "the 3.4 GB entry of #19308"


def test_no_job_installs_requirements_ci_outside_the_venv_cache() -> None:
    """Every job that installs requirements-ci.txt takes it from the content-keyed venv, never straight from PyPI."""
    outside = [
        name
        for name, steps in _step_lists()
        if name != "setup-python-suite/action.yml" and _installs_full_requirements(steps) and not _converted(steps)
    ]
    assert outside == [], f"downloaded again on every run: {outside}"


def test_the_converted_jobs_are_exactly_the_expected_ones() -> None:
    converted: dict = {}
    for name, steps in _step_lists():
        if _converted(steps):
            converted[name] = converted.get(name, 0) + 1
    assert sum(converted.values()) >= 12, "the population (jobs on the venv cache) must not read as empty"
    assert converted == {
        "_gate-generated-types.yml": 1,
        "_gate-security.yml": 1,
        "trajectory-eval.yml": 1,
        "company-os-contract.yml": 2,
        "co-located-smoke.yml": 1,
        "ci.yml": 1,
        "generated-types-autofix/action.yml": 1,
        "marker-tests.yml": 1,
        "_gate-api-wiring.yml": 1,
        "_gate-startup-import-smoke.yml": 1,
        "company-os-workflow-e2e.yml": 1,
        "import-hermeticity-sweep.yml": 1,
        "cache-warm.yml": 1,  # #23497: warms the venv caches from main
        "llm-optimization-real-torch.yml": 1,  # #23520: real torch comes from the suite env, not a forked install
        "built-glob-guards.yml": 1,  # #19353: guards run in the same environment the suite gives them
    }


def test_the_pip_audit_environment_has_no_test_packages_and_its_own_key() -> None:
    steps = _steps(".github/workflows/_gate-security.yml", "dependency-security")
    (suite,) = [s for s in steps if _on_venv_cache([s])]
    assert suite["with"]["test-packages"] == "false" and suite["with"]["slm"] == "false"
    action = _text(".github/actions/setup-python-suite/action.yml")
    assert "PREFIX=venv-ci-requirements" in action and "KIND=audit" in action
    assert "-c constraints/shared.txt" in action


def test_the_suite_can_skip_the_slm_environment() -> None:
    steps = _steps(".github/actions/setup-python-suite/action.yml")
    slm_steps = [s for s in steps if str(s.get("id", "")).endswith("-slm") or "SLM" in str(s.get("name", ""))]
    assert len([s for s in slm_steps if "SLM" in str(s.get("name", ""))]) >= 6, "the SLM steps must be found"
    for step in slm_steps:
        assert "inputs.slm != 'false'" in str(step.get("if")), step.get("name")


def test_every_other_python_job_that_installs_packages_has_the_pip_cache() -> None:
    small = {
        "slm-migration-gate.yml": 1,
        "phase_validation.yml": 1,
        "_gate-generated-types.yml": 1,
        "frontend-codegen-drift.yml": 1,
        "unwired-tracker-audit.yml": 1,
        "_gate-security.yml": 1,
    }
    cached: dict = {}
    for name, steps in _step_lists():
        if name in small and _pip_cached(steps) and not _installs_full_requirements(steps):
            cached[name] = cached.get(name, 0) + 1
    assert sum(cached.values()) >= 6, "the population (small cached sites) must not read as empty"
    assert cached == small


def test_the_unwired_tracker_cache_key_is_not_the_generated_types_key() -> None:
    steps = _steps(".github/workflows/unwired-tracker-audit.yml", "audit")
    (setup,) = [s for s in steps if _uses(s, "actions/setup-python@")]
    assert setup["with"]["cache-dependency-path"].split() == [
        "constraints/shared.txt"
    ], "the shared requirements hash 0fcb565d642b was the key of the 3.4 GB entry"


def test_the_deployment_check_job_uses_the_venv_cache() -> None:
    steps = _steps(".github/workflows/ci.yml", "deployment-check")
    assert _on_venv_cache(steps) and not _pip_cached(steps)
    (suite,) = [s for s in steps if _uses(s, "./.github/actions/setup-python-suite")]
    assert suite["with"]["system-packages"] == "false"


def test_the_autofix_action_uses_the_venv_cache_not_a_pip_directory() -> None:
    steps = _steps(".github/actions/generated-types-autofix/action.yml")
    assert _on_venv_cache(steps) and not _pip_cached(steps)


def test_the_shared_python_action_caches_pip_on_hosted_and_uses_the_host_cache() -> None:
    steps = _steps(".github/actions/setup-python-ci/action.yml")
    (hosted,) = [s for s in steps if _uses(s, "actions/setup-python@")]
    assert (
        hosted["with"]["cache"]
        == "${{ inputs.pip-cache == 'true' && runner.environment != 'self-hosted' && 'pip' || '' }}"
    )
    host = _step(steps, "Host pip download cache (self-hosted)")
    assert host["if"] == _ON_HOST and "host_venv_cache.sh" in host["run"] and "pip-cache" in host["run"]


def test_the_suite_can_skip_the_system_packages() -> None:
    steps = _steps(".github/actions/setup-python-suite/action.yml")
    apt = _step(steps, "Install CI system packages (#14550, #13896)")
    assert apt["env"]["SYSTEM_PACKAGES"] == "${{ inputs.system-packages }}"
    assert "SYSTEM_PACKAGES:-true" in apt["run"]
    # #23520: the input gates the TEST packages only; no exit may precede the pillow header definition.
    before_pillow = apt["run"].split("readonly PILLOW_DEV_PACKAGES=")[0]
    assert "exit 0" not in before_pillow and "test_pkgs=false" in before_pillow


_APT_KEY_ACTION = ".github/actions/apt-archive-key/action.yml"  # the one computation of the key (#23497)


def _apt_key_run() -> str:
    """The script that computes the apt archive key; ci.yml and cache-warm.yml both call its action."""
    (step,) = _steps(_APT_KEY_ACTION)
    return step["run"]


def test_the_apt_archive_key_is_content_addressed_and_saves_nothing_on_a_hit() -> None:
    steps = _steps(".github/workflows/ci.yml", "provision-packages")
    image = {"run": _apt_key_run()}
    assert _step(steps, "Runner image for the apt cache key (#19308)")["uses"] == "./.github/actions/apt-archive-key"
    restore = _step(steps, "Restore the apt archive cache (#18102)")
    save = _step(steps, "Save the apt archive cache (#18102)")
    stage = _step(steps, "Stage the apt archive for the cache (#18102)")
    assert "ImageOS" in image["run"] and "ImageVersion" in image["run"] and "sha256sum" in image["run"]
    assert "run_id" not in image["run"] and "run_attempt" not in image["run"]
    for step in (restore, save):
        assert step["with"]["key"] == "${{ steps.image.outputs.key }}"
    assert restore["id"] == "apt-restore"
    for step in (stage, save):
        assert "steps.apt-restore.outputs.cache-hit != 'true'" in step["if"]
        assert "success()" in step["if"] and "always()" not in step["if"]
        assert _OFF_HOST in step["if"]


_APT_LINES = re.compile(r"apt-get install -y[^\\\n]*")


def test_the_apt_key_hashes_the_install_lines_and_nothing_else_in_the_action() -> None:
    text = _text(".github/actions/setup-python-suite/action.yml")
    lines = _APT_LINES.findall(text)
    assert len(lines) >= 4, "the population (apt-get install lines) must not read as empty"
    assert all("ffmpeg" in line or "tesseract-ocr" in line or "$PILLOW_DEV_PACKAGES" in line for line in lines)
    assert any("$PILLOW_DEV_PACKAGES" in line for line in lines), "the pillow dev package lines are in the population"
    run = _apt_key_run()
    assert "grep -ohE 'apt-get install -y[^\\\\]*|readonly PILLOW_DEV_PACKAGES=.*' \"$suite\"" in run
    assert re.search(r"^\s*readonly PILLOW_DEV_PACKAGES=", text, re.M), "the hashed definition must exist"
    assert "setup-python-suite/action.yml" in run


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


def _evaluate_cache_input(expression: str, environment: str) -> str:
    """Evaluate `${{ A && 'x' || 'y' }}` with GitHub's rules: '' and false are falsy, so `&& ''` falls through."""
    match = re.fullmatch(r"\$\{\{ runner\.environment (==|!=) 'self-hosted' && '(\w*)' \|\| '(\w*)' \}\}", expression)
    assert match, expression
    operator, then, otherwise = match.groups()
    condition = (environment == "self-hosted") == (operator == "==")
    return (then or otherwise) if condition else otherwise


def test_the_frontend_toolchain_uses_the_host_npm_cache_on_the_host() -> None:
    steps = _steps(".github/actions/setup-frontend/action.yml")
    host = _step(steps, "Host npm cache (self-hosted)")
    assert host["if"] == _ON_HOST and "npm-cache" in host["run"]
    cache = _step(steps, "Setup Node.js")["with"]["cache"]
    assert _evaluate_cache_input(cache, "self-hosted") == "", "the host must not use the Actions npm cache"
    assert _evaluate_cache_input(cache, "github-hosted") == "npm"
    assert _evaluate_cache_input("${{ runner.environment == 'self-hosted' && '' || 'npm' }}", "self-hosted") == "npm"


_KEY = re.compile(r"^\s*(?:-\s*)?key:\s*(.+)$")
_UNSTABLE = re.compile(
    r"run_id|run_number|run_attempt|\bdate\b|\bnow\b|timestamp|github\.sha|ref_name|head_ref|github\.(base_)?ref\b",
    re.I,
)


def _cache_keys() -> list:
    """Every `key:` of an actions/cache step (restore, save or both) under .github: (file, line, value)."""
    keys = []
    for path in _YAML_FILES:
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            match = _KEY.match(line)
            if match and any("actions/cache" in prior for prior in lines[max(0, number - 8) : number - 1]):
                keys.append((path.name, number, match.group(1)))
    return keys


def test_no_cache_key_carries_a_run_a_date_or_a_branch() -> None:
    keys = _cache_keys()
    assert len(keys) >= 10, "the population (actions/cache keys) must not read as empty"
    offenders = [f"{f}:{n}: {v}" for f, n, v in keys if _UNSTABLE.search(v)]
    assert offenders == [], f"a key derives from a version source only; a run, date or branch re-saves it: {offenders}"


def test_a_trusted_run_publishes_and_the_host_pip_cache_serves_every_build() -> None:
    steps = _steps(".github/actions/setup-python-suite/action.yml")
    for publish in (
        "Publish the virtualenv to the host cache (self-hosted)",
        "Publish the SLM virtualenv to the host cache (self-hosted)",
    ):
        condition = _step(steps, publish)["if"]
        assert "inputs.trusted == 'true'" in condition
        assert "github.event_name" not in condition, "the trust expression lives once, in ci.yml's changes job"
    callers = [
        step
        for job in ("provision-packages", "python-shard")
        for step in _steps(".github/workflows/ci.yml", job)
        if _on_venv_cache([step])
    ]
    assert len(callers) == 2, "the two self-hosted callers of the suite"
    # #23081: each publishes only when its own route entry put it on the pool.
    trust = [step["with"]["trusted"] for step in callers]
    assert trust == ["${{ matrix.pool }}", "${{ matrix.pool }}"]
    # The lookup runs before the install on the host and exports PIP_CACHE_DIR, so a miss reuses downloaded wheels.
    names = [s.get("id") or s.get("name") for s in steps]
    assert names.index("host-venv") < names.index("Install Python dependencies")
    assert "pip_cache" in _text("scripts/ci/host_venv_cache.sh").split("lookup() {")[1].split("}")[0]
