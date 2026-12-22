# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Self-hosted jobs reuse what the host already has; hosted runners keep actions/cache (#22912).

On the self-hosted host the setup action skips apt (the tools are preinstalled, and a missing one fails
the step), never runs actions/cache, and takes the virtualenv from a host cache keyed exactly like the
hosted cache. Hosted runners take the unchanged path. The apt archive artifact is never produced or
fetched on the host.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404  # runs bash on the action's own step script
from pathlib import Path

import pytest
import yaml
from repo_tests._ci_shards import ci_document
from repo_tests._paths import repo_root

_ACTION = repo_root() / ".github/actions/setup-python-suite/action.yml"
_APT_STEP = "Install CI system packages (#14550, #13896)"
_ON_HOST = "runner.environment == 'self-hosted' && inputs.cold-cache != 'true'"
_OFF_HOST = "runner.environment != 'self-hosted'"
_BASH = shutil.which("bash")


def _steps() -> dict:
    steps = yaml.safe_load(_ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
    return {s.get("id") or s.get("name"): s for s in steps}


@pytest.mark.parametrize(("restore", "lookup"), [("venv-cache", "host-venv"), ("venv-cache-slm", "host-venv-slm")])
def test_actions_cache_runs_only_off_the_host_and_the_host_cache_only_on_it(restore: str, lookup: str) -> None:
    steps = _steps()
    gate = "inputs.slm != 'false' && " if "slm" in restore else ""  # #22924: a job may skip the SLM venv
    assert steps[restore]["if"] == f"{gate}inputs.cold-cache != 'true' && {_OFF_HOST}"
    assert steps[restore]["uses"].startswith("actions/cache/restore@")
    assert steps[lookup]["if"] == f"{gate}{_ON_HOST}"
    assert steps[lookup]["run"].startswith('bash "$HOST_CACHE" lookup ')
    assert steps[lookup]["env"]["HOST_CACHE"].endswith("/scripts/ci/host_venv_cache.sh")


@pytest.mark.parametrize(
    ("restore", "lookup", "key"),
    [
        ("venv-cache", "host-venv", "steps.env.outputs.venv-key"),
        ("venv-cache-slm", "host-venv-slm", "steps.env-slm.outputs.slm-venv-key"),
    ],
)
def test_the_host_cache_and_actions_cache_share_one_key(restore: str, lookup: str, key: str) -> None:
    steps = _steps()
    assert steps[restore]["with"]["key"] == "${{ " + key + " }}"
    assert "${{ " + key + " }}" in steps[lookup]["run"]


@pytest.mark.parametrize(
    ("install", "publish", "lookup"),
    [
        ("Install Python dependencies", "Publish the virtualenv to the host cache (self-hosted)", "host-venv"),
        (
            "Install SLM Python dependencies",
            "Publish the SLM virtualenv to the host cache (self-hosted)",
            "host-venv-slm",
        ),
    ],
)
def test_a_host_miss_installs_into_the_build_path_and_publishes_it(install: str, publish: str, lookup: str) -> None:
    steps = _steps()
    assert f"steps.{lookup}.outputs.hit != 'true'" in steps[install]["if"]
    assert f"steps.{lookup}.outputs.venv ||" in str(steps[install]["env"])
    # Published only from a trusted run: the caller's route entry (`matrix.pool`, #23081) from the one trust
    # expression (#22910, #22924).
    assert f"inputs.trusted == 'true' && steps.{lookup}.outputs.hit == 'false'" in steps[publish]["if"]
    names = list(steps)
    assert names.index(install) < names.index(publish)


_HEADERS = ("jpeglib.h", "zlib.h", "webp/decode.h", "tiff.h", "freetype2/ft2build.h", "lcms2.h")
#: The fake host's compiler and interpreter answer the preflights' own questions and log nothing.
_PYTHON = '#!{bash}\ncase "$*" in\n  *get_config_var*) echo gcc ;;\n  *get_paths*) echo "{inc}" ;;\nesac\n'
_GCC = '#!{bash}\n[ "$1" = "-dumpmachine" ] && echo x86_64-linux-gnu\nexit 0\n'
_HOST_TOOLS = ("ffmpeg", "tesseract", "git", "gcc", "pkg-config")


def _fake_host(tmp_path: Path, missing: tuple) -> Path:
    """The tools, Python.h and codec headers a ready self-hosted host has, minus the names in *missing*."""
    inc, root = tmp_path / "pyinc", tmp_path / "include"
    inc.mkdir()
    root.mkdir()
    if "Python.h" not in missing:
        (inc / "Python.h").write_text("", encoding="utf-8")
    for header in _HEADERS:
        if header not in missing:
            (root / header).parent.mkdir(parents=True, exist_ok=True)
            (root / header).write_text("", encoding="utf-8")
    if "openjpeg.h" not in missing:
        (root / "openjpeg-2.5").mkdir()
        (root / "openjpeg-2.5/openjpeg.h").write_text("", encoding="utf-8")
    return root


def _run_apt_step(
    tmp_path: Path, environment: str, tools: tuple, missing: tuple = (), env: dict | None = None
) -> tuple:
    """Run the apt step with stand-ins: the named tools exist, apt-get and sudo record any call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.write_text("", encoding="utf-8")
    root = _fake_host(tmp_path, missing)
    for name in (*tools, "apt-get", "sudo"):
        (bin_dir / name).write_text(f'#!{_BASH}\necho "{name} $*" >> "{calls}"\n', encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    if "gcc" in tools:
        (bin_dir / "gcc").write_text(_GCC.format(bash=_BASH), encoding="utf-8")
    if "python3" in tools:
        (bin_dir / "python3").write_text(_PYTHON.format(bash=_BASH, inc=tmp_path / "pyinc"), encoding="utf-8")
        (bin_dir / "python3").chmod(0o755)
    # #22910: the self-hosted branch hands PostgreSQL to install_pg_tools.sh, found beside the fallback script.
    (bin_dir / "bash").symlink_to(_BASH)
    stub_dir = tmp_path / "ci"
    stub_dir.mkdir()
    (stub_dir / "install_pg_tools.sh").write_text(
        f'#!{_BASH}\necho "install_pg_tools" >> "{calls}"\n', encoding="utf-8"
    )
    script = [s for s in _steps().values() if s.get("name") == _APT_STEP][0]["run"]
    result = subprocess.run(  # nosec B603  # fixed argv: bash and the action's own step script
        [_BASH, "-c", script],
        env={
            "PATH": str(bin_dir),
            "RUNNER_ENVIRONMENT": environment,
            "APT_FALLBACK_SCRIPT": str(stub_dir / "apt_fallback_mirror.sh"),
            "HOST_INCLUDE_ROOT": str(root),
            **(env or {}),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, calls.read_text(encoding="utf-8")


def test_self_hosted_with_both_tools_skips_apt_and_says_so(tmp_path: Path) -> None:
    result, calls = _run_apt_step(tmp_path, "self-hosted", (*_HOST_TOOLS, "python3"))
    assert result.returncode == 0, result.stderr
    assert "apt cache verdict: skip (self-hosted" in result.stdout
    assert calls == "install_pg_tools\n", "PostgreSQL comes from install_pg_tools.sh, never from apt or sudo"


@pytest.mark.parametrize("present", [("ffmpeg",), ("tesseract",), ()])
def test_self_hosted_missing_a_tool_fails_loudly_and_never_runs_apt(tmp_path: Path, present: tuple) -> None:
    result, calls = _run_apt_step(tmp_path, "self-hosted", present)
    assert result.returncode == 1
    assert "::error title=self-hosted host lacks" in result.stderr
    assert "apt-get" not in calls
    assert "install_pg_tools" not in calls


@pytest.mark.parametrize(
    ("tools", "missing", "named"),
    [
        ((*_HOST_TOOLS[:3], "python3", "pkg-config"), (), "gcc"),
        ((*_HOST_TOOLS, "python3"), ("Python.h",), "Python.h"),
        ((*_HOST_TOOLS[:4], "python3"), (), "pkg-config"),
        ((*_HOST_TOOLS, "python3"), ("tiff.h",), "tiff.h"),
        ((*_HOST_TOOLS, "python3"), ("openjpeg.h",), "openjpeg.h"),
    ],
    ids=["compiler", "Python.h", "pkg-config", "codec-header", "openjpeg"],
)
def test_each_pillow_build_preflight_fails_when_its_piece_is_missing(
    tmp_path: Path, tools: tuple, missing: tuple, named: str
) -> None:
    result, calls = _run_apt_step(tmp_path, "self-hosted", tools, missing)
    assert result.returncode == 1, result.stdout
    assert f"::error title=self-hosted host lacks {named}" in result.stderr
    assert "apt-get" not in calls and "install_pg_tools" not in calls


@pytest.mark.parametrize("tools", [_HOST_TOOLS[2:], _HOST_TOOLS], ids=["no-test-tools", "all-tools"])
def test_self_hosted_system_packages_false_still_preflights_pillow_and_skips_pg_tools(
    tmp_path: Path, tools: tuple
) -> None:
    """#23520: the venv may be built on the host, so the pillow preflight runs; the test tools are not required."""
    result, calls = _run_apt_step(tmp_path, "self-hosted", (*tools, "python3"), env={"SYSTEM_PACKAGES": "false"})
    assert result.returncode == 0, result.stderr
    assert calls == "", "no apt, sudo or pg tools"
    assert "pillow build preflight passed" in result.stdout


def test_self_hosted_system_packages_false_fails_on_a_missing_pillow_header(tmp_path: Path) -> None:
    result, calls = _run_apt_step(
        tmp_path, "self-hosted", (*_HOST_TOOLS[2:], "python3"), ("tiff.h",), env={"SYSTEM_PACKAGES": "false"}
    )
    assert result.returncode == 1
    assert "::error title=self-hosted host lacks tiff.h" in result.stderr
    assert "apt-get" not in calls


def _job_steps(job: str) -> list:
    return ci_document()["jobs"][job]["steps"]


def test_provision_packages_skips_every_apt_archive_step_on_the_host() -> None:
    for step in _job_steps("provision-packages"):
        label = step.get("name") or step.get("uses", "")
        if any(word in label.lower() for word in ("apt", ".debs", "upload-artifact")):
            assert _OFF_HOST in step.get("if", ""), f"{label} must not run on the self-hosted host"
        if "setup-python-suite" in label:
            assert "if" not in step, "the host venv cache is built here, before the shards start"


def test_a_shard_on_the_host_never_fetches_the_apt_debs() -> None:
    (fetch,) = [s for s in _job_steps("python-shard") if "download-artifact" in s.get("uses", "")]
    assert fetch["with"]["name"] == "ci-apt-debs"
    assert fetch["if"] == _OFF_HOST


def test_short_check_on_the_host_installs_into_a_per_job_venv_first() -> None:
    steps = _job_steps("short-check")
    names = [s.get("name") or s.get("uses") for s in steps]
    (venv,) = [s for s in steps if s.get("name") == "Per-job venv and the host pip cache (self-hosted)"]
    assert venv["if"] == "runner.environment == 'self-hosted'"
    assert '"$RUNNER_TEMP/short-check-venv"' in venv["run"] and "host_venv_cache.sh pip-cache" in venv["run"]
    assert names.index(venv["name"]) < names.index("Install what the guards import")


def test_install_pg_tools_is_a_no_op_when_the_host_already_has_postgresql(tmp_path: Path) -> None:
    """#22910: the live-psql tests need real binaries; a host that has them downloads nothing."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("initdb", "pg_ctl", "postgres", "psql", "createdb", "apt-get", "apt-cache"):
        (bin_dir / name).write_text(f'#!{_BASH}\necho "{name} $*" >> "{tmp_path / "calls"}"\n', encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    result = subprocess.run(  # nosec B603  # fixed argv: bash and the repo's own script
        [_BASH, str(repo_root() / "scripts/ci/install_pg_tools.sh")],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "CI_HOST_CACHE_ROOT": str(tmp_path / "cache")},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "already on this host" in result.stdout
    assert not (tmp_path / "calls").exists(), "nothing was resolved or downloaded"
