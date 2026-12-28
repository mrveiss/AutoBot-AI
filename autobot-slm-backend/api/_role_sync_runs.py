# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Role syncs that outlive the request that started them (#23661).

A role sync has no upper bound: several nodes, each with installs of many minutes. The browser and the proxy
give up long before that, so the work runs as its own task. The request waits a short while for it and
otherwise answers "running"; ``GET /code-sync/post-sync-runs/{run_id}`` tells how it ended.

Kept in this process on purpose: the recorded rows are the durable copy, and :func:`recorded_state` reads the
outcome from them after a restart.
"""

from __future__ import annotations

import asyncio
from typing import Any, Coroutine, Iterable

from autobot_shared.async_compat import fire_and_forget

RUNNING, FINISHED, RECORDED = "running", "finished", "recorded"
#: Finished runs still answered from memory.
_KEPT_FINISHED = 20

_runs: dict[str, asyncio.Task] = {}


def _forget_old_runs() -> None:
    finished = [run_id for run_id, task in _runs.items() if task.done()]
    for run_id in finished[:-_KEPT_FINISHED]:
        del _runs[run_id]


async def run_or_leave_running(run_id: str, work: Coroutine[Any, Any, dict], wait_seconds: float) -> dict | None:
    """The result of *work*, or None when it is still running after *wait_seconds*; it then goes on by itself."""
    _forget_old_runs()
    task = _runs[run_id] = fire_and_forget(work, name=f"role-sync-{run_id}")
    done, _ = await asyncio.wait([task], timeout=wait_seconds)
    return task.result() if done else None


def live_state(run_id: str) -> dict | None:
    """How a run of this process stands; None for one it does not know."""
    task = _runs.get(run_id)
    if task is None:
        return None
    if not task.done():
        return {"status": RUNNING}
    if task.cancelled() or task.exception() is not None:
        return {"status": FINISHED, "success": False, "message": "The sync stopped with an error; see the server log"}
    result = task.result()
    return {"status": FINISHED, **{key: result[key] for key in ("success", "message", "nodes_synced", "results")}}


def recorded_state(rows: Iterable[Any], non_aborting: Iterable[str]) -> dict:
    """What the rows alone can tell: a sync that got as far as restarting this server had finished its work."""
    rows = list(rows)
    issued = any(row.success is None for row in rows)
    failed = any(row.success is False and row.category not in non_aborting for row in rows)
    if failed:
        return {"status": RECORDED, "success": False, "message": "A step of the sync failed"}
    if issued:
        return {"status": RECORDED, "success": True, "message": "The server restarted at the end of the sync"}
    message = "How the sync ended is not known: the server restarted meanwhile. Check the recorded steps"
    return {"status": RECORDED, "success": None, "message": message}
