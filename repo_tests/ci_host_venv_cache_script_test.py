# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""scripts/ci/host_venv_cache.sh: the self-hosted host's venv cache (#22912).

A miss names a fresh build path; publishing seals it read-only and links it in by a rename; an
unchanged key is a hit that downloads nothing; a venv changed after sealing is a miss; only the
newest keys survive eviction. A stand-in ``bin/python`` answers ``-m pip freeze --all`` from a file.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import signal
import subprocess  # nosec B404  # runs the repo's own bash script
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts/ci/host_venv_cache.sh"
_BASH = shutil.which("bash")


def _run(root: Path, *args: str, **env: str) -> tuple:
    out, envf = root / "out", root / "env"
    out.write_text("", encoding="utf-8")
    envf.write_text("", encoding="utf-8")
    result = subprocess.run(  # nosec B603  # fixed argv: bash and the repo's own script
        [_BASH, str(_SCRIPT), *args],
        env={
            **os.environ,
            "CI_HOST_CACHE_ROOT": str(root / "cache"),
            "GITHUB_OUTPUT": str(out),
            "GITHUB_ENV": str(envf),
            "RUNNER_TEMP": str(root),
            "CI_HOST_CACHE_PUBLISH": "false",
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    outputs = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    return result, outputs, envf.read_text(encoding="utf-8")


def _build(venv: str, packages: str = "pytest==9.0.0\n") -> None:
    """What the install step does on a miss: a venv at the named path."""
    path = Path(venv)
    (path / "bin").mkdir(parents=True)
    (path / "freeze.txt").write_text(packages, encoding="utf-8")
    python = path / "bin" / "python"
    python.write_text(f'#!{_BASH}\ncat "$(dirname "$0")/../freeze.txt"\n', encoding="utf-8")
    python.chmod(0o755)


def _miss_then_publish(root: Path, key: str, with_link: bool = False, **env: str) -> str:
    result, out, _ = _run(root, "lookup", "backend", key, **env)
    assert result.returncode == 0, result.stderr
    assert out["hit"] == "false"
    _build(out["venv"])
    if with_link:
        (Path(out["venv"]) / "lib64").symlink_to("freeze.txt")
    result, _, _ = _run(root, "publish", "backend", key, out["venv"], **env)
    assert result.returncode == 0, result.stderr
    return out["venv"]


def test_a_miss_names_a_build_path_and_the_host_pip_cache(tmp_path: Path) -> None:
    result, out, env = _run(tmp_path, "lookup", "backend", "k1")
    assert out["hit"] == "false"
    assert Path(out["venv"]).parent == (tmp_path / "cache/venvs/backend").resolve()
    assert Path(out["venv"]).name.startswith("k1.d-")
    assert env == f"PIP_CACHE_DIR={(tmp_path / 'cache').resolve() / 'pip'}\n"
    assert "venv cache: miss (host) key=k1" in result.stdout


def test_an_unchanged_key_is_a_hit_that_downloads_nothing(tmp_path: Path) -> None:
    venv = _miss_then_publish(tmp_path, "k1")
    result, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out == {"hit": "true", "venv": venv}
    assert "venv cache: hit (host) key=k1" in result.stdout and "0 bytes downloaded" in result.stdout
    assert not os.access(Path(venv) / "bin", os.W_OK), "a published venv is sealed read-only"


def test_a_venv_changed_after_sealing_is_a_miss(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    (venv / "freeze.txt").chmod(0o644)
    (venv / "freeze.txt").write_text("pytest==9.0.0\nintruder==1.0\n", encoding="utf-8")
    result, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out["hit"] == "false" and out["venv"] != str(venv)
    assert "::warning title=host venv changed after sealing" in result.stderr


def test_a_file_edited_with_the_same_package_set_is_a_miss(tmp_path: Path) -> None:
    """The digest covers file contents, not the package list: a poisoned module changes no `pip freeze`."""
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    (venv / "bin").chmod(0o755)
    (venv / "bin" / "sitecustomize.py").write_text("# poisoned\n", encoding="utf-8")
    result, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out["hit"] == "false" and out["venv"] != str(venv)
    assert "::warning title=host venv changed after sealing" in result.stderr


def _assert_changed_is_a_miss(tmp_path: Path, venv: Path) -> None:
    result, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out["hit"] == "false" and out["venv"] != str(venv)
    assert "::warning title=host venv changed after sealing" in result.stderr


def test_a_symlink_target_change_is_a_miss(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1", with_link=True))
    venv.chmod(0o755)
    (venv / "lib64").unlink()
    (venv / "lib64").symlink_to("bin")
    _assert_changed_is_a_miss(tmp_path, venv)


def test_a_chmod_change_is_a_miss(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    (venv / "freeze.txt").chmod(0o600)
    _assert_changed_is_a_miss(tmp_path, venv)


def test_an_edit_to_a_file_in_bin_is_a_miss(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    python = venv / "bin" / "python"
    python.chmod(0o755)
    python.write_text(python.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    python.chmod(0o555)
    _assert_changed_is_a_miss(tmp_path, venv)


def test_a_same_size_same_mtime_edit_is_not_detected_by_lookup(tmp_path: Path) -> None:
    """Documented trust model: lookup compares metadata only (one find, no file read), so a same-uid trusted job that
    rewrites a file at the same size and restores its mtime is not caught. Only trusted runs reach the host and the
    seal guards against accidental mutation, not a malicious same-repo job. The publish-time content record, the
    audit trail, still holds the original hash, so a recomputation differs."""
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    target = venv / "freeze.txt"
    before = target.stat()
    target.chmod(0o644)
    target.write_text("pytest==9.0.1\n", encoding="utf-8")  # same length as "pytest==9.0.0\n"
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    target.chmod(before.st_mode & 0o7777)
    assert target.stat().st_size == before.st_size
    _, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out == {"hit": "true", "venv": str(venv)}
    recorded = (venv / ".autobot-content.sha256").read_text(encoding="utf-8")
    assert hashlib.sha256(target.read_bytes()).hexdigest() not in recorded
    assert hashlib.sha256(b"pytest==9.0.0\n").hexdigest() in recorded


def test_a_link_to_an_incomplete_venv_is_removed(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    venv.chmod(0o755)
    (venv / ".autobot-tree.sha256").chmod(0o644)
    (venv / ".autobot-tree.sha256").unlink()
    result, out, _ = _run(tmp_path, "lookup", "backend", "k1")
    assert out["hit"] == "false"
    assert not (tmp_path / "cache/venvs/backend/k1").is_symlink()
    assert "host venv incomplete" in result.stderr


def test_a_concurrent_publish_keeps_the_first_and_the_loser_keeps_its_own(tmp_path: Path) -> None:
    _, first, _ = _run(tmp_path, "lookup", "backend", "k1")
    _, second, _ = _run(tmp_path, "lookup", "backend", "k1")
    _build(first["venv"])
    _build(second["venv"])
    _run(tmp_path, "publish", "backend", "k1", first["venv"])
    result, _, _ = _run(tmp_path, "publish", "backend", "k1", second["venv"])
    assert "published by a concurrent job" in result.stdout
    assert _run(tmp_path, "lookup", "backend", "k1")[1]["venv"] == first["venv"]
    assert Path(second["venv"]).is_dir(), "the loser's job is still using its own build"


def test_eviction_keeps_the_newest_keys(tmp_path: Path) -> None:
    builds = {}
    for age, key in enumerate(("k1", "k2", "k3")):
        builds[key] = _miss_then_publish(tmp_path, key, CI_HOST_CACHE_MIN_AGE_S="0")
        used = tmp_path / "cache/venvs/backend" / f"{key}.used"
        os.utime(used, (1_000_000 + age, 1_000_000 + age))
    builds["k4"] = _miss_then_publish(tmp_path, "k4", CI_HOST_CACHE_MIN_AGE_S="0")
    assert not Path(builds["k1"]).exists()
    assert all(Path(builds[k]).is_dir() for k in ("k2", "k3", "k4"))


def test_eviction_spares_a_key_used_within_the_minimum_age(tmp_path: Path) -> None:
    builds = [_miss_then_publish(tmp_path, key) for key in ("k1", "k2", "k3", "k4")]
    assert all(Path(b).is_dir() for b in builds)


# ------------------------------------------------------------ a kind that never publishes stays bounded (#23938)


def _unpublished(root: Path, key: str, hours_old: int, **env: str) -> Path:
    """One job of a kind that never publishes: a miss, a build, and no publish."""
    result, out, _ = _run(root, "lookup", "audit", key, **env)
    assert result.returncode == 0, result.stderr
    assert out["hit"] == "false"
    _build(out["venv"])
    built = time.time() - hours_old * 3600
    os.utime(out["venv"], (built, built))
    return Path(out["venv"])


def _builds(root: Path, kind: str) -> set[Path]:
    kind_dir = (root / "cache/venvs" / kind).resolve()
    return {kind_dir / name for name in os.listdir(kind_dir) if ".d-" in name}


def test_repeated_lookups_of_a_kind_that_never_publishes_stay_bounded(tmp_path: Path) -> None:
    for run in range(5):
        last = _unpublished(tmp_path, f"k{run % 2}", hours_old=7)
        assert _builds(tmp_path, "audit") == {last}, "a lookup left an expired build behind"


def test_a_lookup_spares_a_build_younger_than_the_minimum_age(tmp_path: Path) -> None:
    running = _unpublished(tmp_path, "k1", hours_old=5)
    second = _unpublished(tmp_path, "k1", hours_old=0)
    assert _builds(tmp_path, "audit") == {running, second}


def test_a_lookup_spares_a_published_build_of_any_age(tmp_path: Path) -> None:
    published = Path(_miss_then_publish(tmp_path, "k1"))
    os.utime(published, (1_000_000, 1_000_000))
    _, out, _ = _run(tmp_path, "lookup", "backend", "k2")
    assert out["hit"] == "false"
    assert published.is_dir()
    assert _run(tmp_path, "lookup", "backend", "k1")[1] == {"hit": "true", "venv": str(published)}


def test_a_lookup_does_not_wait_for_a_clean_up_in_progress(tmp_path: Path) -> None:
    expired = _unpublished(tmp_path, "k1", hours_old=7)
    with (tmp_path / "cache/venvs/audit/.lock").open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result, out, _ = _run(tmp_path, "lookup", "audit", "k2", CI_HOST_CACHE_LOCK_WAIT_S="0")
        assert result.returncode == 0, result.stderr
        assert out["hit"] == "false"
        assert expired.is_dir(), "the clean-up ran without the lock"
    _run(tmp_path, "lookup", "audit", "k2")
    assert not expired.exists()


def test_a_published_build_that_loses_its_key_is_kept_for_the_jobs_on_it(tmp_path: Path) -> None:
    venv = Path(_miss_then_publish(tmp_path, "k1"))
    os.utime(venv, (1_000_000, 1_000_000))
    (venv / "freeze.txt").chmod(0o600)  # the seal no longer matches, so the next lookup drops the key
    assert _run(tmp_path, "lookup", "backend", "k1")[1]["hit"] == "false"
    _run(tmp_path, "lookup", "backend", "k1")
    assert venv.is_dir(), "the build was removed under a job that may still use it"


def test_a_failed_removal_is_a_warning_and_the_lookup_goes_on(tmp_path: Path) -> None:
    expired = _unpublished(tmp_path, "k1", hours_old=7)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "rm").write_text(f"#!{_BASH}\nexit 1\n", encoding="utf-8")
    (stubs / "rm").chmod(0o755)
    result, out, _ = _run(tmp_path, "lookup", "audit", "k2", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode == 0, result.stderr
    assert out["hit"] == "false" and expired.is_dir()
    assert "::warning title=host venv clean-up" in result.stderr
    assert "removed unpublished build" not in result.stdout


def test_a_path_outside_the_cache_is_refused(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, "publish", "backend", "k1", str(tmp_path / "elsewhere"))
    assert result.returncode == 1


def test_a_key_with_a_path_separator_is_refused(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, "lookup", "backend", "../k1")
    assert result.returncode == 2


# ------------------------------------------------------------ one build per key per host (#23660)

_PUBLISHER = {"CI_HOST_CACHE_PUBLISH": "true", "CI_HOST_CACHE_BUILD_HOLD_S": "60"}
_WAITED_OUT = "::warning title=host venv build lock"


def _markers(root: Path) -> list[Path]:
    """The build-lock markers in a test's cache root."""
    return [entry for entry in root.iterdir() if entry.name.endswith(".building")]


@pytest.fixture(name="root")
def _root_releasing_its_holders(tmp_path: Path) -> Iterator[Path]:
    """Removing a marker ends its lock holder, so no test leaves one behind."""
    yield tmp_path
    for marker in _markers(tmp_path):
        marker.unlink(missing_ok=True)


def _second_job(root: Path, key: str) -> subprocess.Popen:
    """A publishing lookup left running, with its own output file."""
    return subprocess.Popen(  # nosec B603  # fixed argv: bash and the repo's own script
        [_BASH, str(_SCRIPT), "lookup", "backend", key],
        env={
            **os.environ,
            **_PUBLISHER,
            "CI_HOST_CACHE_ROOT": str(root / "cache"),
            "GITHUB_OUTPUT": str(root / "second-out"),
            "GITHUB_ENV": str(root / "second-env"),
            "RUNNER_TEMP": str(root),
            "CI_HOST_CACHE_BUILD_WAIT_S": "60",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_a_second_job_with_the_same_key_waits_then_reuses(root: Path) -> None:
    _, first, _ = _run(root, "lookup", "backend", "k1", **_PUBLISHER)
    second = _second_job(root, "k1")
    try:
        assert "pip cache verdict" in second.stdout.readline()
        assert "waiting up to 60s" in second.stdout.readline(), "the second job did not find the key locked"
        time.sleep(1.5)
        assert second.poll() is None, "the second job did not wait for the first job's build"
        _build(first["venv"])
        result, _, _ = _run(root, "publish", "backend", "k1", first["venv"])
        assert result.returncode == 0, result.stderr
        _, errors = second.communicate(timeout=30)
    finally:
        second.kill()
    assert second.returncode == 0, errors
    assert (root / "second-out").read_text(encoding="utf-8") == f"hit=true\nvenv={first['venv']}\n"


def test_a_job_with_a_different_key_does_not_wait(root: Path) -> None:
    _run(root, "lookup", "backend", "k1", **_PUBLISHER)
    result, out, _ = _run(root, "lookup", "backend", "k2", **_PUBLISHER, CI_HOST_CACHE_BUILD_WAIT_S="30")
    assert out["hit"] == "false"
    assert "waiting" not in result.stdout and _WAITED_OUT not in result.stderr


def test_a_dead_lock_holder_releases_the_lock(root: Path) -> None:
    _run(root, "lookup", "backend", "k1", **_PUBLISHER)
    (marker,) = _markers(root)
    os.kill(int(marker.read_text(encoding="utf-8")), signal.SIGKILL)
    result, out, _ = _run(root, "lookup", "backend", "k1", CI_HOST_CACHE_BUILD_WAIT_S="30")
    assert out["hit"] == "false"
    assert _WAITED_OUT not in result.stderr, "the dead holder still held the lock"


def test_a_wait_past_the_bound_builds_its_own_copy(root: Path) -> None:
    _, first, _ = _run(root, "lookup", "backend", "k1", **_PUBLISHER)
    result, out, _ = _run(root, "lookup", "backend", "k1", **_PUBLISHER, CI_HOST_CACHE_BUILD_WAIT_S="1")
    assert result.returncode == 0, result.stderr
    assert out["hit"] == "false" and out["venv"] != first["venv"]
    assert _WAITED_OUT in result.stderr
    assert len(_markers(root)) == 1, "a job that did not get the lock must not claim to hold it"


def test_a_job_that_will_not_publish_does_not_hold_the_lock(root: Path) -> None:
    _run(root, "lookup", "backend", "k1")
    result, _, _ = _run(root, "lookup", "backend", "k1", **_PUBLISHER, CI_HOST_CACHE_BUILD_WAIT_S="30")
    assert "waiting" not in result.stdout


# --- the host mypy incremental cache (#22918) ----------------------------------------------------------------------


def _mypy_cache(root: Path, name: str, content: str) -> Path:
    """A job's `.mypy_cache`: one entry file holding `content`."""
    cache = root / name
    cache.mkdir(parents=True)
    (cache / "meta.json").write_text(content, encoding="utf-8")
    return cache


def test_a_cold_host_mypy_cache_is_a_miss_that_copies_nothing(tmp_path: Path) -> None:
    result, out, _ = _run(tmp_path, "mypy-restore", "mypy-k1", "mypy-", str(tmp_path / "dest"))
    assert result.returncode == 0, result.stderr
    assert out["hit"] == "miss" and not (tmp_path / "dest").exists()


def test_a_saved_mypy_cache_is_an_exact_hit_with_its_content(tmp_path: Path) -> None:
    src = _mypy_cache(tmp_path, "job1", "first")
    assert _run(tmp_path, "mypy-save", "mypy-k1", str(src))[0].returncode == 0
    result, out, _ = _run(tmp_path, "mypy-restore", "mypy-k1", "mypy-", str(tmp_path / "dest"))
    assert out["hit"] == "exact", result.stdout
    assert (tmp_path / "dest/meta.json").read_text(encoding="utf-8") == "first"


def test_a_changed_key_seeds_from_the_newest_key_with_the_prefix_only(tmp_path: Path) -> None:
    _run(tmp_path, "mypy-save", "mypy-linux-a", str(_mypy_cache(tmp_path, "j1", "old")), CI_HOST_CACHE_MIN_AGE_S="0")
    _run(tmp_path, "mypy-save", "other-b", str(_mypy_cache(tmp_path, "j2", "unrelated")), CI_HOST_CACHE_MIN_AGE_S="0")
    result, out, _ = _run(tmp_path, "mypy-restore", "mypy-linux-b", "mypy-linux-", str(tmp_path / "dest"))
    assert out["hit"] == "partial", result.stdout
    assert (tmp_path / "dest/meta.json").read_text(encoding="utf-8") == "old", "the prefix match, not the newest dir"
    miss = _run(tmp_path, "mypy-restore", "mypy-win-b", "mypy-win-", str(tmp_path / "dest2"))[1]
    assert miss["hit"] == "miss"


def test_a_second_save_of_one_key_replaces_the_first(tmp_path: Path) -> None:
    _run(tmp_path, "mypy-save", "mypy-k1", str(_mypy_cache(tmp_path, "j1", "first")))
    result, _, _ = _run(tmp_path, "mypy-save", "mypy-k1", str(_mypy_cache(tmp_path, "j2", "second")))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "cache/mypy/mypy-k1/meta.json").read_text(encoding="utf-8") == "second"
    assert [p.name for p in (tmp_path / "cache/mypy").iterdir() if p.is_dir()] == ["mypy-k1"]


def test_a_save_sweeps_the_temporary_directory_a_killed_save_left(tmp_path: Path) -> None:
    stale = tmp_path / "cache/mypy/.tmp-mypy-k0-1"
    stale.mkdir(parents=True)
    os.utime(stale, (1_000_000, 1_000_000))
    result, _, _ = _run(tmp_path, "mypy-save", "mypy-k1", str(_mypy_cache(tmp_path, "j1", "first")))
    assert result.returncode == 0, result.stderr
    assert not stale.exists()


def test_saving_a_missing_cache_directory_fails_loudly(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, "mypy-save", "mypy-k1", str(tmp_path / "absent"))
    assert result.returncode == 1 and "::error title=mypy cache" in result.stderr


def test_mypy_cache_eviction_keeps_the_newest_keys(tmp_path: Path) -> None:
    for age, key in enumerate(("k1", "k2", "k3", "k4")):
        src = _mypy_cache(tmp_path, f"job-{key}", key)
        _run(tmp_path, "mypy-save", f"mypy-{key}", str(src), CI_HOST_CACHE_MIN_AGE_S="0")
        os.utime(tmp_path / "cache/mypy" / f"mypy-{key}", (1_000_000 + age, 1_000_000 + age))
    _run(tmp_path, "mypy-save", "mypy-k5", str(_mypy_cache(tmp_path, "job-k5", "k5")), CI_HOST_CACHE_MIN_AGE_S="0")
    kept = sorted(p.name for p in (tmp_path / "cache/mypy").iterdir() if not p.name.startswith("."))
    assert kept == ["mypy-k3", "mypy-k4", "mypy-k5"], kept
