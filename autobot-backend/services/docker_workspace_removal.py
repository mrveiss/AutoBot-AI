# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Removal of a task workspace's Docker objects (#20976).

A removal answers truthfully: an object that is not there counts as removed, and any
other error raises :class:`WorkspaceRemovalError`, so the caller keeps its
record and can try again.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


class WorkspaceRemovalError(Exception):
    """Docker did not remove a workspace's container or volume; its record is still kept."""


def _remove(kind: str, fetch: Callable[[str], Any], name: str, not_found: type[Exception]) -> None:
    """Force-remove one Docker object; one that is already gone is removed."""
    try:
        fetch(name).remove(force=True)
    except not_found:
        return
    except Exception as exc:  # the SDK raises its own types, and the connection its own
        logger.error("workspace: %s %s was not removed: %s", kind, name, exc)
        raise WorkspaceRemovalError(f"{kind} {name} was not removed") from exc


def remove_container_and_volume(client: Any, container_id: str, volume_name: str, not_found: type[Exception]) -> None:
    """Remove the container, then its volume. Safe to repeat; *not_found* is the SDK's error for a missing object."""
    _remove("container", client.containers.get, container_id, not_found)
    _remove("volume", client.volumes.get, volume_name, not_found)


async def destroy_each(destroy: Callable[[str], Awaitable[None]], task_ids: Iterable[str]) -> list[str]:
    """Destroy every one of *task_ids*; one that cannot be removed stays and does not stop the rest."""
    destroyed: list[str] = []
    for task_id in task_ids:
        try:
            await destroy(task_id)
        except WorkspaceRemovalError as exc:
            logger.warning("workspace: task=%s stays, removal failed: %s", task_id, exc)
            continue
        destroyed.append(task_id)
    return destroyed
