# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``resolve_pinned_python`` uses a matching interpreter, else builds one pinned venv once (#22937).

The interpreter and pip are a fake ``python3.0`` script: ``-m venv DIR`` creates a fake venv python,
``-m pip`` appends its argv to a log. So "installs nothing on a cache hit" is read off that log, and no
real package is installed.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404  # fixed argv, no shell
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_ROOT = repo_root()
_RESOLVER = _ROOT / "scripts/lib/hook-python.sh"
_SCRIPT = _ROOT / "scripts/regen-generated-api-types.sh"
_PINS = "fastapi pydantic"
_FAKE = """#!/usr/bin/env bash
case "$1" in
    -c) exit 0 ;;
    -I)
        if [ -f "$(dirname "$0")/../pyvenv.cfg" ]; then [ -z "${FAKE_VENV_MISMATCH:-}" ]
        else [ "${FAKE_SYSTEM_MATCH:-}" = 1 ]; fi ;;
    -m)
        if [ "$2" = venv ]; then
            mkdir -p "$3/bin" && cp "$0" "$3/bin/python" && : > "$3/pyvenv.cfg"
        else
            echo "$*" >> "$FAKE_PIP_LOG"
            if [ -n "${FAKE_RACE:-}" ]; then  # a concurrent winner publishes the final dir meanwhile
                final="$(dirname "$0")"; final="${final%/bin}"; final="${final%.build.*}"
                mkdir -p "$final/bin" && cp "$0" "$final/bin/python" && : > "$final/pyvenv.cfg"
            fi
            [ -z "${FAKE_PIP_FAIL:-}" ]
        fi ;;
esac
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "repo"
    (bin_dir := tmp_path / "bin").mkdir()
    root.mkdir()
    (root / ".python-version").write_text("3.0\n", encoding="utf-8")
    (root / "constraints.txt").write_text("fastapi==1.0\npydantic==2.0\nother==3\n", encoding="utf-8")
    (root / "reqs.txt").write_text("-r nested/inner.txt\n", encoding="utf-8")
    (root / "nested").mkdir()
    (root / "nested/inner.txt").write_text("fastapi\n", encoding="utf-8")
    (fake := bin_dir / "python3.0").write_text(_FAKE, encoding="utf-8")
    fake.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "VIRTUAL_ENV": "",
        "FAKE_PIP_LOG": str(tmp_path / "pip.log"),
        "ROOT": str(root),
    }


def _resolve(env: dict[str, str], **extra: str) -> subprocess.CompletedProcess[str]:
    cmd = (
        f'. "{_RESOLVER}"; resolve_pinned_python --root "$ROOT" --constraints constraints.txt '
        f'--pins "{_PINS}" --requirements reqs.txt'
    )
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", cmd], capture_output=True, text=True, env={**env, **extra}, check=False
    )


def _installs(env: dict[str, str]) -> list[str]:
    log = Path(env["FAKE_PIP_LOG"])
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_a_matching_interpreter_is_used_as_is(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_SYSTEM_MATCH="1")
    assert done.returncode == 0 and done.stdout == "python3.0", done.stderr
    assert not _installs(env) and not Path(env["XDG_CACHE_HOME"]).exists()


def test_a_mismatch_builds_the_pinned_venv_once_and_reuses_it(env: dict[str, str]) -> None:
    first = _resolve(env)
    cache = Path(env["XDG_CACHE_HOME"]) / "autobot/hook-venvs"
    assert first.returncode == 0, first.stderr
    assert first.stdout.startswith(str(cache)) and first.stdout.endswith("/bin/python"), first.stdout
    installs = _installs(env)
    assert len(installs) == 1 and "-c constraints.txt" in installs[0] and "-r reqs.txt" in installs[0]
    again = _resolve(env)
    assert again.stdout == first.stdout and _installs(env) == installs, "a cache hit must install nothing"
    assert [p.name for p in cache.iterdir()] == [Path(first.stdout).parent.parent.name], "no temp dirs left"


def test_no_install_refuses_a_mismatch_and_builds_nothing(env: dict[str, str]) -> None:
    """CI passes --no-install (#22926): a prepared interpreter off its pins fails, no second venv."""
    cmd = (
        f'. "{_RESOLVER}"; resolve_pinned_python --root "$ROOT" --constraints constraints.txt '
        f'--pins "{_PINS}" --requirements reqs.txt --no-install'
    )
    done = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env=env, check=False)  # nosec B603 B607
    assert done.returncode == 1 and done.stdout == "" and "--no-install" in done.stderr, done.stderr
    assert not _installs(env) and not Path(env["XDG_CACHE_HOME"]).exists()


def test_a_changed_pin_builds_a_new_venv(env: dict[str, str]) -> None:
    first = _resolve(env)
    constraints = Path(env["ROOT"]) / "constraints.txt"
    constraints.write_text(constraints.read_text(encoding="utf-8").replace("2.0", "2.1"), encoding="utf-8")
    second = _resolve(env)
    assert second.returncode == 0 and second.stdout != first.stdout and len(_installs(env)) == 2


def test_any_constraints_change_rebuilds_because_the_file_is_in_the_closure(env: dict[str, str]) -> None:
    first = _resolve(env)
    constraints = Path(env["ROOT"]) / "constraints.txt"
    constraints.write_text(constraints.read_text(encoding="utf-8").replace("other==3", "other==4"), encoding="utf-8")
    assert _resolve(env).stdout != first.stdout and len(_installs(env)) == 2


def _cache(env: dict[str, str]) -> Path:
    return Path(env["XDG_CACHE_HOME"]) / "autobot/hook-venvs"


def test_a_nested_requirement_change_rebuilds(env: dict[str, str]) -> None:
    first = _resolve(env)
    inner = Path(env["ROOT"]) / "nested/inner.txt"
    inner.write_text("fastapi\npydantic\n", encoding="utf-8")
    second = _resolve(env)
    assert second.returncode == 0 and second.stdout != first.stdout and len(_installs(env)) == 2


def test_a_failing_pip_publishes_nothing(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_PIP_FAIL="1")
    assert done.returncode == 1 and done.stdout == ""
    assert not list(_cache(env).iterdir()), "no half-built or temp dir may remain"


def test_pins_that_still_mismatch_after_the_install_publish_nothing(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_VENV_MISMATCH="1")
    assert done.returncode == 1 and done.stdout == ""
    assert not list(_cache(env).iterdir())


def test_the_loser_of_a_concurrent_build_uses_the_winners_dir(env: dict[str, str]) -> None:
    done = _resolve(env, FAKE_RACE="1")
    assert done.returncode == 0, done.stderr
    assert [p.name for p in _cache(env).iterdir()] == [Path(done.stdout).parent.parent.name]


def test_pruning_keeps_the_current_and_three_newest_stale_venvs(env: dict[str, str]) -> None:
    cache = _cache(env)
    for i in range(5):
        (stale := cache / f"stale{i}").mkdir(parents=True)
        os.utime(stale, (old := 1_000_000 + i, old))
    (cache / "x.build.abc").mkdir()
    os.utime(cache / "x.build.abc", (1_000_000, 1_000_000))
    done = _resolve(env)
    names = sorted(p.name for p in cache.iterdir())
    current = Path(done.stdout).parent.parent.name
    assert done.returncode == 0 and names == sorted(["stale2", "stale3", "stale4", current])


def test_a_cache_hit_touches_the_venv_and_prunes_nothing(env: dict[str, str]) -> None:
    first = _resolve(env)
    stale = _cache(env) / "stale"
    stale.mkdir()
    os.utime(stale, (1_000_000, 1_000_000))
    assert _resolve(env).stdout == first.stdout and stale.exists()


def test_a_missing_interpreter_is_reported_without_a_setup_step(env: dict[str, str]) -> None:
    (Path(env["ROOT"]) / ".python-version").write_text("99.0\n", encoding="utf-8")
    done = _resolve(env)
    assert done.returncode == 1 and done.stdout == ""
    assert "ERROR: no Python 99.0+ interpreter found." in done.stderr
    assert ".python-version requires 99.0" in done.stderr
    assert "Install" not in done.stderr and "create the repo venv" not in done.stderr, done.stderr
    assert not _installs(env)


def test_the_regen_script_resolves_through_the_pinned_resolver_and_names_no_manual_step() -> None:
    text = _SCRIPT.read_text(encoding="utf-8")
    assert "resolve_pinned_python" in text and "hook-python.sh" in text
    assert "setup-ci-parity-env" not in text, "no manual setup step may remain in the hook"
    assert os.access(_SCRIPT, os.X_OK)
