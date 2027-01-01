# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Webhook turns of one chat run in the order received; a slow one runs behind the request (#23107).

A transcription can take long, and a webhook that waits for it holds the channel's delivery. A slow turn, and
every later turn of the same chat while one is running, is answered in the background. The order, and the refusal of
a second copy of an update that is still held, are kept within one backend process: two processes that receive
one chat's messages do not know of each other. Polled Telegram updates have their own dispatcher
(``services/telegram_polling.py``) and do not come here.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Dict, Optional, Set

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)


class _Chat:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.turns = 0
        self.behind = 0


_chats: Dict[str, _Chat] = {}
#: The turns running behind their request; held so they are not collected while they run.
background: Set[asyncio.Task] = set()
#: The updates waiting or running, by the caller's claim, so one the channel sends again is not answered twice.
_held: Set[str] = set()

Turn = Callable[[], Awaitable[None]]


async def run_in_chat_order(
    key: str, turn: Turn, *, slow: bool, claim: str = "", check: Optional[Callable[[], Awaitable[object]]] = None
) -> None:
    """Run *turn* after the chat's earlier turns; return at once when it is to run behind the request.

    The turn's place is taken before anything is awaited. A turn that is to run behind the request first awaits
    *check*, and is dropped, with the error raised to the request, when that fails. A *claim* that is already
    held is a second copy of the same update and is ignored. With ``AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX`` turns
    already behind, the caller waits instead.
    """
    if claim and claim in _held:
        return
    _held.add(claim)
    chat = _chats.setdefault(key, _Chat())
    behind = (slow or chat.behind > 0) and len(background) < int(env("AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX"))
    chat.turns += 1
    chat.behind += behind
    ready: asyncio.Future = asyncio.get_running_loop().create_future()
    # A task also for a turn that is awaited: tasks start in the order made, so the lock is taken in that order.
    task = asyncio.create_task(_run(key, chat, turn, behind, claim, ready))
    if behind:
        background.add(task)
        task.add_done_callback(background.discard)
    await _release(ready, check if behind else None)
    if not behind:
        await task


async def _release(ready: asyncio.Future, check: Optional[Callable[[], Awaitable[object]]]) -> None:
    """Let the turn run once *check* passes; drop it when *check* raises."""
    passed = False
    try:
        if check is not None:
            await check()
        passed = True
    finally:
        ready.set_result(passed)


async def _run(key: str, chat: _Chat, turn: Turn, behind: bool, claim: str, ready: asyncio.Future) -> None:
    try:
        async with chat.lock:
            if await ready:
                await turn()
    except Exception as exc:
        if not behind:
            raise  # the request is still there to answer it
        logger.error("A channel turn running behind its request failed: %s", describe_failure(exc))
    finally:
        _held.discard(claim)
        chat.turns -= 1
        chat.behind -= behind
        if not chat.turns:
            _chats.pop(key, None)
