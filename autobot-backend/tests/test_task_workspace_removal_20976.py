# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20976: a removal Docker did not carry out is a failure, and the workspace's record stays."""

from __future__ import annotations

import pytest

import services.docker_task_workspace as dtw
from services.docker_task_workspace import _redis_meta_key
from services.docker_workspace_removal import WorkspaceRemovalError
from tests import test_task_workspace as base

manager, mock_docker, mock_redis = base.manager, base.mock_docker, base.mock_redis  # its fixtures


def _stored(mock_redis, task_id: str, last_active: float | None = None) -> None:
    info = base._make_info(task_id, f"cid-{task_id}")
    info.last_active = info.last_active if last_active is None else last_active
    base._store_info(mock_redis, info)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["containers", "volumes"])
async def test_a_failed_removal_keeps_the_record_and_a_second_try_succeeds(manager, mock_redis, mock_docker, failing):
    _stored(mock_redis, "task-kept")
    target = getattr(mock_docker, failing).get.return_value
    target.remove.side_effect = [dtw.APIError("in use"), None]

    with pytest.raises(WorkspaceRemovalError):
        await manager.destroy("task-kept")
    assert mock_redis.get(_redis_meta_key("task-kept")) is not None

    await manager.destroy("task-kept")
    assert mock_redis.get(_redis_meta_key("task-kept")) is None


@pytest.mark.asyncio
async def test_objects_already_gone_count_as_removed(manager, mock_redis, mock_docker):
    _stored(mock_redis, "task-gone")
    mock_docker.containers.get.side_effect = dtw.NotFound("no such container")
    mock_docker.volumes.get.side_effect = dtw.NotFound("no such volume")

    await manager.destroy("task-gone")

    assert mock_redis.get(_redis_meta_key("task-gone")) is None


@pytest.mark.asyncio
async def test_one_failed_removal_does_not_stop_the_idle_sweep(manager, mock_redis, mock_docker):
    _stored(mock_redis, "task-a", 1.0)
    _stored(mock_redis, "task-b", 2.0)
    mock_docker.containers.get.return_value.remove.side_effect = [dtw.APIError("busy"), None]

    assert len(await manager.gc_idle()) == 1


@pytest.mark.asyncio
async def test_at_the_limit_a_failed_removal_destroys_no_other_workspace(manager, mock_redis, mock_docker, monkeypatch):
    monkeypatch.setattr(dtw, "_MAX_WORKSPACES", 2)
    _stored(mock_redis, "task-old", 1.0)
    _stored(mock_redis, "task-new", 2.0)
    mock_docker.containers.get.return_value.remove.side_effect = [dtw.APIError("busy"), None]

    with pytest.raises(WorkspaceRemovalError):
        await manager._enforce_quota()

    assert mock_redis.get(_redis_meta_key("task-old")) is not None
    assert mock_redis.get(_redis_meta_key("task-new")) is not None
