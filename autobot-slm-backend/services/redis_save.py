# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Have Redis write its data to its file, and say whether that file is a new one (#24395).

Redis saves in a child process and answers ``BGSAVE`` before the child has written anything. ``INFO persistence``
tells when the last save that worked ended, and that is the only thing that tells a new file from the previous one:
the exit code of ``redis-cli`` is 0 for an error reply as well. So the time is read before the save is asked for, and
has to differ afterwards. It counts whole seconds, hence the wait until Redis's clock has left the second of the
last save: one more save can't end in that second then.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Tuple

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from services.backup_file import shown_output

logger = get_logger(__name__)

#: Longest time for the save, and before it for a save that is already running.
REDIS_SAVE_TIMEOUT_S = env_int_clamped("AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S", 300, min_v=10, max_v=7200)
_POLL_S = 2  # seconds between two questions

_STARTED = "Background saving started"
#: In the refusals that pass by themselves: a save, or a rewrite of the append-only file, is running.
_BUSY = ("in progress", "right now")

#: Runs the given Redis commands on the node; (success, output).
AskRedis = Callable[..., Awaitable[Tuple[bool, str]]]


@dataclass(frozen=True)
class _SaveState:
    """What Redis says about its saves, in one answer."""

    run_id: str
    clock: int
    last_save: int
    saving: bool


async def _save_state(ask: AskRedis) -> Tuple[_SaveState | None, str]:
    """(the state, None when Redis did not give it; the output)."""
    _, output = await ask("TIME", "INFO server", "INFO persistence")
    lines = [line.strip() for line in output.splitlines()]
    fields = dict(line.split(":", 1) for line in lines if ":" in line)
    try:
        state = _SaveState(
            run_id=fields["run_id"],
            clock=int(next(line for line in lines if line.isdigit())),
            last_save=int(fields["rdb_last_save_time"]),
            saving=fields["rdb_bgsave_in_progress"] != "0",
        )
    except (KeyError, ValueError, StopIteration):
        return None, output
    return state, output


async def _start_save(ask: AskRedis) -> Tuple[_SaveState | None, str]:
    """(the state from before the save that was started, or None; then why none was).

    A save that is running already is not taken: it holds the data of when it began, which is before the backup.
    """
    deadline = time.monotonic() + REDIS_SAVE_TIMEOUT_S
    while True:
        state, output = await _save_state(ask)
        if state is None:
            return None, f"Redis did not say when it last saved its data: {shown_output(output)}"
        if not state.saving and state.clock != state.last_save:
            _, reply = await ask("BGSAVE")
            if _STARTED in reply:
                return state, ""
            if not any(text in reply for text in _BUSY):
                return None, f"Redis did not start to save its data: {shown_output(reply)}"
        if time.monotonic() >= deadline:
            return None, f"Redis was still busy with an earlier save or rewrite after {REDIS_SAVE_TIMEOUT_S} seconds"
        await asyncio.sleep(_POLL_S)


async def save_redis_data(ask: AskRedis) -> str | None:
    """Save Redis's data now; None once its file is from a save begun after this call, else why it is not."""
    before, refusal = await _start_save(ask)
    if before is None:
        return refusal
    deadline = time.monotonic() + REDIS_SAVE_TIMEOUT_S
    while True:
        state, _ = await _save_state(ask)  # a question that got lost is asked again
        if state and state.run_id != before.run_id:
            return "Redis was restarted while it saved its data"
        if state and state.last_save != before.last_save:
            logger.info("Redis saved its data (last save: %d)", state.last_save)
            return None
        if state and not state.saving:
            return "Redis could not save its data; its own log says why"
        if time.monotonic() >= deadline:
            return f"Redis did not finish saving its data within {REDIS_SAVE_TIMEOUT_S} seconds"
        await asyncio.sleep(_POLL_S)
