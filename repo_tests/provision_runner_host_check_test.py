# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""`scripts/provision-runner-host.sh --check` reports every provisioning row (#23208).

The script runs against a fake host: a PATH of stub commands (systemctl, dpkg-query, apt-get,
sudo, python) and directories under tmp_path in place of /etc and /var. Nothing touches the
real machine.
"""

from __future__ import annotations

import hashlib
import io
import os
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts" / "provision-runner-host.sh"
_UNIT = "actions.runner.example-repo.fake-1.service"
_STUBS = {
    "systemctl": (
        'case "$1" in\n'
        '  list-unit-files) echo "$FAKE_UNIT enabled" ;;\n'
        '  show) echo "$FAKE_RUNNER_DIR" ;;\n'
        '  is-enabled) [ -e "$FAKE_STATE/masked" ] && echo masked || echo enabled ;;\n'
        '  mask) touch "$FAKE_STATE/masked" ;;\n'
        "esac\n"
    ),
    "dpkg-query": '[ -e "$FAKE_STATE/apt-installed" ] && printf "install ok installed"\n',
    "apt-get": 'touch "$FAKE_STATE/apt-installed"\n',
    "add-apt-repository": "exit 0\n",
    "sudo": 'exec "$@"\n',
    "nproc": "echo 8\n",
    "dconf": "exit 0\n",  # apply runs `dconf update` when dconf exists: unstubbed it rewrites the real /etc/dconf
    "python3.14": (
        'case "$*" in\n' '  "--version") echo "Python 3.14.0" ;;\n' '  "-m venv "*) mkdir -p "$3" ;;\n' "esac\n"
    ),
}


def _write_stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def host(tmp_path: Path) -> dict[str, str]:
    """A fake host: stub commands first on PATH, config roots redirected under tmp_path."""
    stubs, state, runner = tmp_path / "bin", tmp_path / "state", tmp_path / "runner"
    for d in (stubs, state, runner):
        d.mkdir()
    for name, body in _STUBS.items():
        _write_stub(stubs / name, body)
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16384000 kB\n", encoding="utf-8")
    return {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_UNIT": _UNIT,
        "FAKE_STATE": str(state),
        "FAKE_RUNNER_DIR": str(runner),
        "RUNNER_UNITS": _UNIT,
        "RUNNER_MEMINFO": str(meminfo),
        "RUNNER_SYSTEMD_DIR": str(tmp_path / "systemd"),
        "RUNNER_DISK_TMP_ROOT": str(tmp_path / "disktmp"),
        "RUNNER_TOOL_CACHE_DIR": str(tmp_path / "toolcache"),
        "RUNNER_LOGIND_DIR": str(tmp_path / "logind"),
        "RUNNER_DCONF_DIR": str(tmp_path / "dconf"),
    }


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed script path, stubbed environment
        ["bash", str(_SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _add_toolcache_python(env: dict[str, str]) -> None:
    x64 = Path(env["RUNNER_TOOL_CACHE_DIR"]) / "Python" / "3.14.0" / "x64"
    (x64 / "bin").mkdir(parents=True)
    _write_stub(x64 / "bin" / "python", "exit 0\n")


def test_check_on_a_bare_host_reports_every_row_and_fails(host: dict[str, str]) -> None:
    result = _run(host, "--check")
    assert result.returncode != 0
    for row in (
        "MemoryMax=",
        "MemorySwapMax=",
        "OOMPolicy=continue",
        "BindPaths=",
        "ExecStartPre=",
        "runner .env is missing 'PYTEST_XDIST_AUTO_NUM_WORKERS=",
        "RUNNER_TOOL_CACHE=",
        "package tesseract-ocr",
        "no tool-cache python",
        f"{_UNIT}:",
    ):
        assert row in result.stdout, f"--check did not report {row!r}:\n{result.stdout}"


def test_check_without_the_flag_skips_the_laptop_rows(host: dict[str, str]) -> None:
    assert "laptop:" not in _run(host, "--check").stdout
    with_flag = _run(host, "--check", "--laptop-power").stdout
    for row in ("logind", "desktop power manager", "sleep.target", "hibernate.target"):
        assert row in with_flag


def test_apply_writes_the_dropin_and_env_then_check_passes(host: dict[str, str]) -> None:
    _add_toolcache_python(host)
    applied = _run(host, "--apply", "--laptop-power")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    dropin = Path(host["RUNNER_SYSTEMD_DIR"]) / f"{_UNIT}.d" / "10-autobot-ci.conf"
    text = dropin.read_text(encoding="utf-8")
    for key in ("MemoryMax=14400M", "MemorySwapMax=4000M", "OOMPolicy=continue", "PrivateTmp=no", ":/tmp"):
        assert key in text
    env = (Path(host["FAKE_RUNNER_DIR"]) / ".env").read_text(encoding="utf-8")
    assert "PYTEST_XDIST_AUTO_NUM_WORKERS=7" in env  # 14400 MB holds 7 two-GB workers, 8 cores
    again = _run(host, "--check", "--laptop-power")
    assert again.returncode == 0, again.stdout


def test_a_stale_dropin_is_reported(host: dict[str, str]) -> None:
    _add_toolcache_python(host)
    assert _run(host, "--apply").returncode == 0
    dropin = Path(host["RUNNER_SYSTEMD_DIR"]) / f"{_UNIT}.d" / "10-autobot-ci.conf"
    dropin.write_text(dropin.read_text(encoding="utf-8").replace("OOMPolicy=continue", "OOMPolicy=stop"))
    result = _run(host, "--check")
    assert result.returncode != 0
    assert "missing 'OOMPolicy=continue'" in result.stdout


def test_a_missing_mode_is_a_usage_error(host: dict[str, str]) -> None:
    assert _run(host).returncode == 2
    assert os.access(_SCRIPT, os.X_OK)


_VERSION = "3.14.0"


def _toolcache_archive(tmp_path: Path) -> tuple[Path, str]:
    """A python-versions style tarball holding a working stub interpreter, and its SHA-256."""
    body = b"#!/usr/bin/env bash\nexit 0\n"
    archive = tmp_path / "python.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("bin/python")
        info.size, info.mode = len(body), 0o755
        tar.addfile(info, io.BytesIO(body))
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


def _x64(env: dict[str, str]) -> Path:
    return Path(env["RUNNER_TOOL_CACHE_DIR"]) / "Python" / _VERSION / "x64"


def _with_archive(host: dict[str, str], archive: Path, sha: str | None) -> dict[str, str]:
    env = dict(host, RUNNER_TOOLCACHE_PYTHON_ARCHIVE=str(archive), RUNNER_TOOLCACHE_PYTHON_VERSION=_VERSION)
    if sha is not None:
        env["RUNNER_TOOLCACHE_PYTHON_SHA256"] = sha
    return env


def test_apply_refuses_an_archive_without_a_pinned_digest(host: dict[str, str], tmp_path: Path) -> None:
    archive, _sha = _toolcache_archive(tmp_path)
    result = _run(_with_archive(host, archive, None), "--apply")
    assert result.returncode != 0 and "RUNNER_TOOLCACHE_PYTHON_SHA256" in result.stdout
    assert not _x64(host).exists()


def test_apply_never_extracts_an_archive_whose_digest_differs(host: dict[str, str], tmp_path: Path) -> None:
    archive, sha = _toolcache_archive(tmp_path)
    result = _run(_with_archive(host, archive, "0" * len(sha)), "--apply")
    assert result.returncode != 0 and "does not match" in result.stdout
    assert not (_x64(host) / "bin" / "python").exists()


def test_apply_installs_an_archive_that_matches_its_pinned_digest(host: dict[str, str], tmp_path: Path) -> None:
    archive, sha = _toolcache_archive(tmp_path)
    result = _run(_with_archive(host, archive, sha.upper()), "--apply")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (_x64(host) / "bin" / "python").is_file()
    assert (_x64(host).parent / "x64.complete").exists()


def test_another_cached_python_does_not_satisfy_the_required_version(host: dict[str, str], tmp_path: Path) -> None:
    """A healthy 3.13 cache must not stop `--apply` from installing the required 3.14.0, and it stays in place."""
    other = _x64(host).parent.parent / "3.13.0" / "x64" / "bin"
    other.mkdir(parents=True)
    _write_stub(other / "python", "exit 0\n")
    archive, sha = _toolcache_archive(tmp_path)
    result = _run(_with_archive(host, archive, sha), "--apply")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (_x64(host) / "bin" / "python").is_file() and (other / "python").is_file()


def test_a_tool_cache_python_that_cannot_import_pip_is_reinstalled(host: dict[str, str], tmp_path: Path) -> None:
    broken = _x64(host) / "bin"
    broken.mkdir(parents=True)
    _write_stub(broken / "python", "exit 1\n")  # `import pip` fails: the OS libpython shadows the bundled one
    archive, sha = _toolcache_archive(tmp_path)
    result = _run(_with_archive(host, archive, sha), "--apply")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "exit 1" not in (broken / "python").read_text(encoding="utf-8")


def test_the_runner_env_keeps_its_mode_after_the_rewrite(host: dict[str, str]) -> None:
    _add_toolcache_python(host)
    env_file = Path(host["FAKE_RUNNER_DIR"]) / ".env"
    env_file.write_text("KEEP=1\n", encoding="utf-8")
    env_file.chmod(0o640)
    assert _run(host, "--apply").returncode == 0
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    assert "KEEP=1" in env_file.read_text(encoding="utf-8")


def test_the_default_package_list_covers_what_the_suite_preflight_demands(host: dict[str, str]) -> None:
    """#23538 review: a host the provisioner calls ready must not fail setup-python-suite's pillow preflight."""
    import re

    action = (_SCRIPT.parents[1] / ".github/actions/setup-python-suite/action.yml").read_text(encoding="utf-8")
    wanted = re.search(r'readonly PILLOW_DEV_PACKAGES="([^"]+)"', action).group(1).split()
    out = _run(host, "--check").stdout
    for pkg in (*wanted, "build-essential", "python3-dev"):
        assert f"package {pkg} " in out, f"--check does not cover {pkg}:\n{out}"
    assert _run({**host, "RUNNER_APT_PACKAGES": "jq"}, "--check").stdout.count("package ") == 1  # contrast
