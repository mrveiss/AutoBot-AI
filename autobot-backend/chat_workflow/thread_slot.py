# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One turn at a time on a chat's graph thread, across workers (#16805).

Every turn of a chat shares one LangGraph thread, so a turn must not start while an earlier one may still be
writing. A turn holds an exclusive work claim (``autobot_shared.coordination.work_claims``) for as long as it may
write, and renews it. A turn that cannot take it within ``AUTOBOT_CHAT_TURN_SLOT_WAIT_SECONDS`` does not run.

* The claim is renewed, and asked for again after an outage, for as long as the turn runs. A claim that another
  turn then holds ends this turn; an outage alone does not.
* A worker that dies stops renewing: its claim ends after :data:`SLOT_TTL_SECONDS` and the next turn runs. A
  command its process had started on a host is not known to have ended.
* With Redis down or hanging, turns of OTHER workers cannot be seen. The turn then waits only for the turns of its
  own process and runs, and a warning says so.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any, Awaitable, Callable

from autobot_shared.coordination.work_claims import ClaimConflict, list_claims, release_scope, renew, try_acquire
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger

from .turn_marks import REDIS_CALL_SECONDS, awaits_approval, write_turn_report

logger = get_logger(__name__)

#: How long a new turn waits for the earlier one. Above the write limit, so a turn that was cancelled has
#: either ended or is known to still be writing.
SLOT_WAIT_SECONDS: float = env_float_clamped("AUTOBOT_CHAT_TURN_SLOT_WAIT_SECONDS", default=100.0, positive_finite=True)
SLOT_TTL_SECONDS = 30
_POLL_SECONDS = 0.2
_AGENT = "chat-turn"
_WITHDRAWN = {
    None: "",
    True: " The approval request was withdrawn.",
    False: " The approval request could not be withdrawn.",
}


class ThreadBusy(Exception):
    """An earlier turn of this chat may still be writing and the wait is over."""


def _scope(session_id: str) -> str:
    return "queue:chat-turn." + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32]


_SEEING_OUT: "set[asyncio.Task[None]]" = set()


async def thread_held(session_id: str) -> bool:
    """True while some turn, on any worker, holds the chat's thread. False when that cannot be asked."""
    try:
        async with asyncio.timeout(REDIS_CALL_SECONDS):
            return any(claim.scope == _scope(session_id) for claim in await list_claims("queue"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cannot see the thread claim of session %s: %s", session_id, exc)
        return False


class Slot:
    """One turn's hold on its chat's thread."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.holder = uuid.uuid4().hex
        self._renewer: "asyncio.Task[None] | None" = None
        self._may_hold = False  # a claim of this holder may be in the registry

    async def _try(self) -> "bool | None":
        """True: held now. False: another turn holds it. None: the claim registry cannot be asked."""
        self._may_hold = True  # before the call: one cut off in flight may still have landed
        try:
            async with asyncio.timeout(REDIS_CALL_SECONDS):
                result = await try_acquire(
                    _scope(self.session_id),
                    agent_id=_AGENT,
                    task_id=self.holder,
                    intent="a chat turn may be writing on this thread",
                    ttl_s=SLOT_TTL_SECONDS,
                )
        except Exception as exc:  # noqa: BLE001 - an outage must not stop every chat
            logger.warning("Cannot see other workers' turns of session %s: %s", self.session_id, exc)
            return None
        if isinstance(result, ClaimConflict):
            self._may_hold = False
            return False
        return True

    async def take(self, local_busy: Callable[[], bool], on_lost: "Callable[[], Awaitable[Any]] | None" = None) -> None:
        """Return once no other turn may be writing; raise :class:`ThreadBusy` at the limit.

        *on_lost* ends the turn, should another turn come to hold the thread later.
        """
        loop = asyncio.get_running_loop()
        until = loop.time() + SLOT_WAIT_SECONDS
        seen_held, failing_since = False, None
        while True:
            if not local_busy():
                held = await self._try()
                if held is None:
                    failing_since = loop.time() if failing_since is None else failing_since
                else:
                    seen_held, failing_since = seen_held or not held, None
                # Once another turn was seen to hold it, one failed poll is not its end: only errors that outlast
                # the claim's life are.
                unseen = held is None and (not seen_held or loop.time() - failing_since > SLOT_TTL_SECONDS)
                if held or (unseen and not local_busy()):
                    self._renewer = asyncio.create_task(self._renew(on_lost))  # also after None: it keeps asking
                    return
            if loop.time() >= until:
                raise ThreadBusy(self.session_id)
            await asyncio.sleep(_POLL_SECONDS)

    async def _keep(self) -> "bool | None":
        """Renew the claim, or take it again; the answers of :meth:`_try`."""
        try:
            async with asyncio.timeout(REDIS_CALL_SECONDS):
                if await renew(_scope(self.session_id), agent_id=_AGENT, task_id=self.holder, ttl_s=SLOT_TTL_SECONDS):
                    return True
        except Exception as exc:  # noqa: BLE001 - tried again at the next interval
            logger.warning("Could not renew the thread claim of session %s: %s", self.session_id, exc)
            return None
        return await self._try()

    async def _renew(self, on_lost: "Callable[[], Awaitable[Any]] | None") -> None:
        while True:
            await asyncio.sleep(SLOT_TTL_SECONDS / 3)
            if await self._keep() is False:
                logger.error("Another turn holds the thread of session %s: ending this one", self.session_id)
                if on_lost is not None:
                    await on_lost()
                return

    async def release(self) -> None:
        """Stop renewing, then clear this holder's claim; each step is limited in time."""
        renewer, self._renewer = self._renewer, None
        if renewer is not None:
            renewer.cancel()
            await asyncio.wait({renewer}, timeout=REDIS_CALL_SECONDS)
        if not self._may_hold:
            return
        self._may_hold = False
        try:
            async with asyncio.timeout(REDIS_CALL_SECONDS):
                await release_scope(_scope(self.session_id), agent_id=_AGENT, task_id=self.holder)
        except Exception as exc:  # noqa: BLE001 - it expires by itself
            logger.warning("Could not release the thread claim of session %s: %s", self.session_id, exc)

    async def let_go(
        self,
        strays: list,
        on_late: "Callable[[str], Awaitable[None]] | None",
        done: Callable[[], Any],
        withdraw: "Callable[[], Awaitable[bool | None]] | None" = None,
    ) -> None:
        """Give up the thread, unless a write of this turn is still running: then only after it.

        *strays* are ``(future, what)``; *on_late* stores a line about each and *done* follows the release. A write that
        never ends keeps the claim, so later messages are refused until this process restarts. *withdraw* denies
        an approval that a late write queued: True when it did, False when it could not, None when there was none.
        """
        if not strays:
            await self.release()
            return
        task = asyncio.create_task(self._see_out(strays, on_late, done, withdraw))
        _SEEING_OUT.add(task)
        task.add_done_callback(_SEEING_OUT.discard)

    async def _see_out(
        self,
        strays: list,
        on_late: "Callable[[str], Awaitable[None]] | None",
        done: Callable[[], Any],
        withdraw: "Callable[[], Awaitable[bool | None]] | None",
    ) -> None:
        for stray, what in list(strays):
            await asyncio.wait({stray})
            line = write_turn_report(stray, what)
            if awaits_approval(stray):
                withdrawn = None if withdraw is None else await withdraw()
                line = f"Not run, it needed an approval after the reply had stopped: {what}." + _WITHDRAWN[withdrawn]
            if on_late is None or line is None:
                continue
            try:
                await on_late(line)
            except Exception as exc:  # noqa: BLE001
                logger.error("Could not store a late write's outcome for session %s: %s", self.session_id, exc)
        strays.clear()
        await self.release()
        done()
