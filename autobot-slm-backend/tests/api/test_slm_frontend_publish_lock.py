# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Staged frontend publishes of one root are serialized by one lock file (#22819).

Real ``fcntl`` on a tmp dir: the contender is a second open file description on the same lock file,
which ``flock`` treats as a different holder exactly as a second process would.
"""

import asyncio
import fcntl
import importlib.util
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import services.slm_frontend_build as slm_frontend_build  # noqa: E402
from autobot_shared.subprocess_reap import sudo_argv_within  # noqa: E402
from services.deploy_artifacts import SLM_FRONTEND_PUBLISH_LOCK  # noqa: E402
from services.slm_frontend_build import (  # noqa: E402
    PublishLockTimeout,
    _prune_old_builds,
    _publish_lock,
    publish_frontend_build,
)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _seed_builds(root: Path, ids: list[str], served: str) -> None:
    for build_id in ids:
        bundle = root / f"dist-{build_id}"
        bundle.mkdir(parents=True)
        (bundle / "index.html").write_text(build_id, encoding="utf-8")
    (root / "current").symlink_to(f"dist-{served}")


def _hold(root: Path) -> int:
    """Another publisher holding the per-root lock: a separate descriptor on the same file."""
    fd = os.open(root / SLM_FRONTEND_PUBLISH_LOCK, os.O_RDONLY | os.O_CREAT, 0o660)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _try_lock(root: Path) -> bool:
    fd = os.open(root / SLM_FRONTEND_PUBLISH_LOCK, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def _write_bundle_sync(frontend_dir: str, build_id: str) -> None:
    bundle = Path(frontend_dir) / f"dist-{build_id}"
    bundle.mkdir()
    (bundle / "index.html").write_text(build_id, encoding="utf-8")


async def _write_bundle(frontend_dir: str, build_id: str, *_args) -> bool:
    await asyncio.to_thread(_write_bundle_sync, frontend_dir, build_id)
    return True


@pytest.fixture
def short_wait():
    with (
        patch.object(slm_frontend_build, "_LOCK_WAIT_SECONDS", 1),
        patch.object(slm_frontend_build, "_LOCK_POLL_SECONDS", 0.05),
    ):
        yield


def test_a_second_publish_times_out_without_building_flipping_pruning_or_removing(tmp_path, short_wait) -> None:
    ids = [f"2026010{n}T000000000Z" for n in range(1, 7)]
    _seed_builds(tmp_path, ids, served=ids[0])
    (tmp_path / "dist").mkdir()
    holder = _hold(tmp_path)
    try:
        with patch.object(slm_frontend_build, "_npm_build_slm", new=AsyncMock(return_value=True)) as build:
            result = _run(publish_frontend_build(str(tmp_path)))
    finally:
        os.close(holder)

    assert result is False
    build.assert_not_called()
    assert os.readlink(tmp_path / "current") == f"dist-{ids[0]}"
    assert not (tmp_path / "previous").exists()
    assert sorted(p.name for p in tmp_path.glob("dist-*")) == [f"dist-{i}" for i in ids]
    assert (tmp_path / "dist").is_dir()


def test_a_timed_out_publish_logs_an_error_and_raises_from_the_lock(tmp_path, short_wait, caplog) -> None:
    holder = _hold(tmp_path)
    try:
        with caplog.at_level("ERROR"), pytest.raises(PublishLockTimeout):
            _run(_enter_lock(tmp_path))
    finally:
        os.close(holder)

    assert any("could not take the frontend publish lock" in r.getMessage() for r in caplog.records)


async def _enter_lock(root: Path) -> None:
    async with _publish_lock(root):
        pass


def test_a_second_publish_waits_for_the_first_then_publishes(tmp_path) -> None:
    _seed_builds(tmp_path, ["20260101T000000000Z"], served="20260101T000000000Z")
    holder = _hold(tmp_path)
    threading.Timer(0.3, os.close, args=(holder,)).start()
    started = time.monotonic()

    with (
        patch.object(slm_frontend_build, "_LOCK_WAIT_SECONDS", 10),
        patch.object(slm_frontend_build, "_LOCK_POLL_SECONDS", 0.05),
        patch.object(slm_frontend_build, "_npm_build_slm", new=_write_bundle),
    ):
        result = _run(publish_frontend_build(str(tmp_path)))

    assert result is True
    assert time.monotonic() - started >= 0.25
    assert os.readlink(tmp_path / "current") != "dist-20260101T000000000Z"
    assert os.readlink(tmp_path / "previous") == "dist-20260101T000000000Z"


def test_the_prune_and_a_full_publish_never_touch_the_lock_file(tmp_path) -> None:
    ids = [f"2026010{n}T000000000Z" for n in range(1, 7)]
    _seed_builds(tmp_path, ids, served=ids[0])
    lock = tmp_path / SLM_FRONTEND_PUBLISH_LOCK
    lock.write_text("", encoding="utf-8")

    _prune_old_builds(tmp_path)

    assert lock.is_file()
    kept_newest_plus_older_served = slm_frontend_build._RELEASE_KEEP + 1
    assert len(list(tmp_path.glob("dist-*"))) == kept_newest_plus_older_served

    with patch.object(slm_frontend_build, "_npm_build_slm", new=_write_bundle):
        assert _run(publish_frontend_build(str(tmp_path))) is True
    assert lock.is_file()


def test_the_lock_is_released_when_the_publish_body_raises(tmp_path) -> None:
    async def _boom() -> None:
        async with _publish_lock(tmp_path):
            raise RuntimeError("publish body failed")

    with pytest.raises(RuntimeError, match="publish body failed"):
        _run(_boom())

    assert _try_lock(tmp_path)


def test_the_lock_is_released_after_a_publish_whose_build_fails(tmp_path) -> None:
    with patch.object(slm_frontend_build, "_npm_build_slm", new=AsyncMock(return_value=False)):
        assert _run(publish_frontend_build(str(tmp_path))) is False

    assert _try_lock(tmp_path)


def test_the_chown_repair_runs_before_the_lock_file_is_opened(tmp_path) -> None:
    """#22819: on a root-owned tree the lock's O_CREAT open fails until the chown has run, so chown goes first."""
    calls: list[str] = []

    async def _chown(_frontend_dir: str) -> None:
        assert not (tmp_path / SLM_FRONTEND_PUBLISH_LOCK).exists(), "the lock file was opened before the chown"
        calls.append("chown")

    real_lock = slm_frontend_build._publish_lock

    def _recording_lock(root: Path):
        calls.append("lock")
        return real_lock(root)

    with (
        patch.object(slm_frontend_build, "_SLM_FRONTEND_DIR", str(tmp_path)),
        patch.object(slm_frontend_build, "_chown_slm_frontend", new=_chown),
        patch.object(slm_frontend_build, "_publish_lock", new=_recording_lock),
        patch.object(slm_frontend_build, "_install_build_publish_locked", new=AsyncMock(return_value=True)),
    ):
        assert _run(slm_frontend_build.build_slm_frontend()) is True

    assert calls == ["chown", "lock"]


def test_a_lock_freed_after_the_deadline_is_not_taken() -> None:
    """The deadline is checked before every retry: a lock that frees after it must not result in a publish."""
    with (
        patch.object(slm_frontend_build, "_LOCK_WAIT_SECONDS", 1),
        patch.object(slm_frontend_build, "time", MagicMock(monotonic=MagicMock(side_effect=[0.0, 0.8, 1.5]))),
        patch.object(slm_frontend_build.asyncio, "sleep", new=AsyncMock()) as sleeper,
        patch.object(slm_frontend_build, "_try_flock", side_effect=[False]) as attempt,
    ):
        with pytest.raises(slm_frontend_build.PublishLockTimeout):
            _run(slm_frontend_build._take_lock(0, Path("lock")))

    assert attempt.call_count == 1, "a retry ran after the deadline"
    assert sleeper.await_args.args[0] == pytest.approx(0.2), "the sleep ran past the deadline"


class _HungProc:
    """A stand-in for an npm process whose output never arrives (no real subprocess is spawned)."""

    pid = 424242

    async def communicate(self):
        await asyncio.sleep(3600)


@pytest.mark.parametrize("outcome", ("timeout", "cancel"))
def test_an_interrupted_npm_process_group_is_reaped_before_the_lock_can_be_released(tmp_path, outcome) -> None:
    """#22819: a build that outlives its timeout, or is cancelled, must not keep writing under a released lock."""
    proc = _HungProc()
    expected = asyncio.TimeoutError if outcome == "timeout" else asyncio.CancelledError

    async def _drive() -> None:
        timeout = 0.05 if outcome == "timeout" else 30
        task = asyncio.ensure_future(slm_frontend_build._run_npm(["npm", "ci"], str(tmp_path), timeout))
        if outcome == "cancel":
            await asyncio.sleep(0.05)
            task.cancel()
        await task

    with (
        patch.object(slm_frontend_build.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)) as spawn,
        patch.object(slm_frontend_build, "kill_and_reap", new=AsyncMock()) as reap,
    ):
        with pytest.raises(expected):
            _run(_drive())

    assert spawn.await_args.kwargs["start_new_session"] is True, "npm must lead its own process group"
    reap.assert_awaited_once()
    assert reap.await_args.args == (proc,)
    assert reap.await_args.kwargs == {
        "process_group": True,
        "terminate_first": True,
        "bounded": True,
        "grace": slm_frontend_build.KILL_GRACE_S,
    }


def test_a_limit_too_short_for_the_change_of_owner_is_refused_by_name(monkeypatch, caplog):
    """#23744: root needs time to end its own command, so the log names the setting and the limit used instead."""
    monkeypatch.setenv("SLM_FRONTEND_CHOWN_TIMEOUT_SECONDS", "5")
    spec = importlib.util.spec_from_file_location("slm_frontend_build_short_limit", slm_frontend_build.__file__)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    with caplog.at_level("WARNING"):
        spec.loader.exec_module(module)

    assert "SLM_FRONTEND_CHOWN_TIMEOUT_SECONDS=5.0 is outside" in caplog.text
    assert sudo_argv_within(module._CHOWN_TIMEOUT_SECONDS, "true")[:2] == ["sudo", "timeout"]
