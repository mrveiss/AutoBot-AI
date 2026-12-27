# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A resolve job is over when its services were checked, also when its last step ends the SLM backend (#24021)."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.fake_async_session import FakeAsyncSession

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

from services.startup_reconcile import _reconcile_component_sync_jobs  # noqa: E402

cs = import_code_sync()
_SELF = cs._SELF_SERVICE_NAME


def _job(**values) -> SimpleNamespace:
    row = dict(job_id="job-1", component=_SELF, status="running", success=None, deps_changed=False)
    row.update(message=None, post_steps=None, completed_at=None)
    return SimpleNamespace(**{**row, **values})


@contextlib.contextmanager
def _world(row, **code_sync):
    """The job's collaborators replaced; *row* is the only job in the database."""
    db = MagicMock()
    db.session.return_value = FakeAsyncSession(default_result=[row])
    names = {
        "get_default_source_dir": MagicMock(return_value="/src/component"),
        "get_release_component_dir": MagicMock(return_value="/deployed/component"),
        "_check_resolve_deletion_guard": AsyncMock(return_value=True),
        "_ensure_autobot_shared_synced": AsyncMock(return_value=(True, "", [])),
        "_snapshot_component": AsyncMock(return_value=None),
        "_rsync_component_local": AsyncMock(return_value=(True, "")),
        "_advance_node_version_if_fully_synced": AsyncMock(),
        "record_backend_start": AsyncMock(),
        "_running_tasks": {},
        **code_sync,
    }
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.dict(sys.modules, {"services.database": MagicMock(db_service=db)}))
        for name, value in names.items():
            stack.enter_context(patch.object(cs, name, value))
        yield
    cs._restart_pending = False


def _systemctl(row, returncode):
    """A ``systemctl restart`` that ends with *returncode*, and what the job row held when it was started."""
    seen = []

    async def _exec(*argv, **_options):
        seen.append((argv[-1], row.status, row.message, row.post_steps))
        proc = MagicMock(returncode=returncode)
        proc.communicate = AsyncMock(return_value=(b"", b""))
        return proc

    return seen, patch.object(cs.asyncio, "create_subprocess_exec", _exec)


def test_a_restart_that_ends_this_process_leaves_the_job_for_the_next_start() -> None:
    row = _job()
    seen, systemctl = _systemctl(row, -15)
    steps = AsyncMock(return_value=(True, ["pip: ok"], True))
    with _world(row, _run_post_sync_steps=steps), systemctl:
        asyncio.run(cs._run_component_resolve_job("job-1", _SELF))

    assert [call[:3] for call in seen] == [(_SELF, "running", cs.OWN_RESTART_AHEAD)], "saved before the restart"
    assert "pip: ok" in seen[0][3]
    assert (row.status, row.success, row.deps_changed) == ("running", None, True)


def test_a_restart_that_did_not_happen_is_not_a_success() -> None:
    row = _job()
    _, systemctl = _systemctl(row, 1)
    steps = AsyncMock(return_value=(False, ["pip: ok"], True))
    with _world(row, _run_post_sync_steps=steps), systemctl:
        asyncio.run(cs._run_component_resolve_job("job-1", _SELF))

    assert (row.status, row.success) == ("not_confirmed", False)
    assert _SELF in row.message


@pytest.mark.parametrize(
    ("last_step", "status"),
    [("health: ok", "completed"), (cs.not_confirmed_step("autobot-backend", "no healthy answer"), "not_confirmed")],
)
def test_another_component_is_restarted_and_checked_before_its_job_is_over(last_step, status) -> None:
    row = _job(component="autobot-backend")

    async def _steps(_component, _source, _deployed, restart=True, snapshot=None):
        assert restart is True and row.completed_at is None
        return False, ["restart: autobot-backend", last_step], True

    with _world(row, _run_post_sync_steps=_steps):
        asyncio.run(cs._run_component_resolve_job("job-1", "autobot-backend"))

    assert row.status == status
    assert row.completed_at is not None


def test_the_copy_a_rollback_restores_is_taken_before_the_new_files_arrive() -> None:
    order = MagicMock()
    order.snapshot = AsyncMock(return_value="/snapshots/before")
    order.rsync = AsyncMock(return_value=(True, ""))
    order.steps = AsyncMock(return_value=(False, [], True))
    world = dict(_snapshot_component=order.snapshot, _rsync_component_local=order.rsync)
    with _world(_job(component="autobot-backend"), _run_post_sync_steps=order.steps, **world):
        asyncio.run(cs._run_component_resolve_job("job-1", "autobot-backend"))

    assert [call[0] for call in order.mock_calls] == ["snapshot", "rsync", "steps"]
    assert order.steps.await_args.kwargs["snapshot"] == "/snapshots/before"


def test_a_second_resync_waits_until_the_first_is_checked() -> None:
    """Otherwise a rollback of the first would undo the files of the second."""
    log: list[str] = []

    async def _rsync(*_args, **_options):
        log.append("rsync")
        return True, ""

    async def _steps(*_args, **_options):
        for _ in range(5):
            await asyncio.sleep(0)
        log.append("checked")
        return False, [], True

    async def _both() -> None:
        jobs = (cs._run_component_resolve_job(job_id, "autobot-ai-stack") for job_id in ("job-1", "job-2"))
        await asyncio.gather(*jobs)

    with _world(_job(component="autobot-ai-stack"), _rsync_component_local=_rsync, _run_post_sync_steps=_steps):
        asyncio.run(_both())

    assert log == ["rsync", "checked"] * 2


def test_without_a_saved_job_the_slm_backend_is_not_restarted() -> None:
    """The next start would take the job for an interrupted one and run the update again."""
    row = _job()
    seen, systemctl = _systemctl(row, -15)
    world = dict(
        _run_post_sync_steps=AsyncMock(return_value=(False, ["pip: ok"], True)),
        save_job_before_own_restart=AsyncMock(side_effect=RuntimeError("no database")),
    )
    with _world(row, **world), systemctl:
        asyncio.run(cs._run_component_resolve_job("job-1", _SELF))

    assert seen == []
    assert (row.status, row.success) == ("not_confirmed", False)
    assert "not restarted" in row.post_steps


def test_a_failed_restart_of_another_service_is_not_a_success() -> None:
    """The process from before the update still answers its health URL, so only the restart itself can tell."""
    steps: list[str] = []
    _, systemctl = _systemctl(_job(), 1)
    with _world(_job()), systemctl:
        asyncio.run(cs._restart_component_services("autobot-backend", steps))

    assert cs.resolve_outcome("autobot-backend", steps, True)[:2] == ("not_confirmed", False)


@pytest.mark.parametrize("healthy", [True, False])
def test_the_shared_library_job_is_saved_before_our_own_restart_too(healthy) -> None:
    """Both ways out of the check end in our own restart: the last dependent, or the rollback that restarts them all."""
    row = _job(component="autobot_shared")
    seen, systemctl = _systemctl(row, -15)
    world = dict(
        _compute_deps_changed=AsyncMock(return_value=False),
        _ensure_autobot_shared_symlink=AsyncMock(),
        installed_units=AsyncMock(side_effect=lambda units, steps: units),
        _wait_component_healthy=AsyncMock(return_value=healthy),
        watch_units=AsyncMock(return_value=True),
    )
    with _world(row, **world), systemctl:
        asyncio.run(cs._run_component_resolve_job("job-1", "autobot_shared"))

    assert seen[-1][:3] == (_SELF, "running", cs.OWN_RESTART_AHEAD)
    assert cs.failed_before_own_restart(seen[-1][3].split("\n")) is not healthy
    assert row.completed_at is None


async def _start_again() -> None:
    """The lifespan step itself: such a job is not run a second time, and its finish runs in the background."""
    with patch.dict(sys.modules, {"api.code_sync": cs}), patch.object(cs, "_run_component_resolve_job") as again:
        await _reconcile_component_sync_jobs()
    again.assert_not_called()
    await asyncio.gather(*cs._running_tasks.values())


@pytest.mark.parametrize(
    ("saved", "status", "success"),
    [
        ("pip: ok", "completed", True),
        (cs.not_confirmed_step("autobot-celery", "unit is 'activating'"), "not_confirmed", False),
        (cs.ROLLBACK_STARTED, "failed", False),
        (cs.unknown_unit_step(["npu-worker"]), "failed", False),
    ],
)
def test_the_next_start_gives_the_job_its_final_state(saved, status, success) -> None:
    row = _job(message=cs.OWN_RESTART_AHEAD, post_steps=f"rsync: ok\n{saved}")
    with _world(row, _wait_component_healthy=AsyncMock(return_value=True)):
        asyncio.run(_start_again())

    assert (row.status, row.success) == (status, success)
    assert row.completed_at is not None


def test_the_slm_backend_is_asked_on_a_route_that_needs_no_login() -> None:
    """``/code-sync/status`` answers 401 to the poll, so the check could never confirm the SLM backend."""
    assert cs._COMPONENT_HEALTH_URLS[_SELF].endswith("/api/health")
