# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One writer at a time for an entry's stored metadata (#24316).

Stored metadata is read, changed and written as one record, so every such write holds the entry's claim in
``work_claims`` and reads the entry inside it. The claim is not waited for: a second writer is refused.

The claim lasts ``CLAIM_TTL_S`` and is renewed at a third of that for as long as the block runs. A process
that stops leaves a claim that expires by itself.
"""

import asyncio
import functools
import json
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, Dict

from fastapi import HTTPException
from redis.exceptions import RedisError

from autobot_shared.async_compat import finish_through_cancel
from autobot_shared.content_digest import content_digest
from autobot_shared.coordination.work_claims import (
    CLAIM_TTL_S,
    ClaimConflictError,
    ClaimUnavailable,
    renew,
    work_claim,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from knowledge.utils import decode_id_list

logger = get_logger(__name__)

#: The lists of people and teams an entry names.
LIST_KEYS = ("shared_with", "group_ids")
#: The fields that say who may read an entry.
CHANGE_KEYS = LIST_KEYS + ("visibility", "organization_id")

BUSY = "Another change to this entry is running. Read the entry again and retry."
UNAVAILABLE = "Changes to this entry cannot be coordinated right now. Nothing was changed."

_AGENT_ID = "kb-fact-writer"
#: The claim identity of the running request, so a write inside a held claim re-enters it.
_TASK_ID: ContextVar[str | None] = ContextVar("kb_fact_claim_task", default=None)
_OUTAGE = (ClaimUnavailable, RedisError, OSError)


class FactNotWritten(RuntimeError):
    """The entry's claim could not be had, so nothing was written; ``flag`` and ``reason`` say why."""

    flag: str
    reason: str

    def __init__(self) -> None:
        super().__init__(self.reason)


class FactBusy(FactNotWritten):
    """Another writer holds the entry."""

    flag, reason = "busy", BUSY


class FactClaimUnavailable(FactNotWritten):
    """The claim store cannot be asked."""

    flag, reason = "unavailable", UNAVAILABLE


def fact_refusal(refused: FactNotWritten) -> Dict:
    """The error answer a knowledge-base method gives for *refused*."""
    return {"status": "error", "message": refused.reason, refused.flag: True}


async def claimed_write(write: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run one store write of a claimed entry in a thread; a cancel waits for it, so the claim outlives it."""
    return await finish_through_cancel(asyncio.to_thread(write, *args, **kwargs), name="knowledge entry write")


async def _keep_claim(scope: str, task_id: str) -> None:
    """Renew the claim while its block runs, so a slow write keeps it."""
    while True:
        await asyncio.sleep(max(1, CLAIM_TTL_S // 3))
        try:
            if not await renew(scope, agent_id=_AGENT_ID, task_id=task_id):
                logger.error("Claim %s was no longer held at renew", scope)
                return
        except _OUTAGE as exc:  # the next round tries again; the claim has its TTL until then
            logger.warning("Renewing claim %s failed: %s", scope, describe_failure(exc))


@asynccontextmanager
async def fact_claim(fact_id: str) -> AsyncIterator[None]:
    """Hold *fact_id*'s claim for the block; re-entrant within one request."""
    task_id = _TASK_ID.get() or f"kb-{uuid.uuid4()}"
    scope = f"kb:shares/{content_digest(fact_id)}"
    claim = work_claim(
        scope,
        agent_id=_AGENT_ID,
        task_id=task_id,
        intent="change one knowledge entry's metadata",
    )
    try:
        await claim.__aenter__()
    except ClaimConflictError as exc:
        raise FactBusy() from exc
    except _OUTAGE as exc:
        logger.error("Claim store unavailable, entry %s not changed: %s", fact_id, describe_failure(exc))
        raise FactClaimUnavailable() from exc
    token = _TASK_ID.set(task_id)
    keeper = asyncio.create_task(_keep_claim(scope, task_id))
    try:
        yield
    finally:
        keeper.cancel()
        _TASK_ID.reset(token)
        try:
            await claim.__aexit__(None, None, None)
        except _OUTAGE as exc:  # the block's own outcome stands; the claim's TTL frees the entry
            logger.error("Claim on entry %s not released, it will expire: %s", fact_id, describe_failure(exc))


@asynccontextmanager
async def share_write(fact_id: str, authorize: Callable[[], Awaitable[Dict]]) -> AsyncIterator[Dict]:
    """The metadata to change who reads *fact_id*, read and authorized again inside the claim.

    *authorize* reads the stored entry, raises for a caller who may not write it and returns its metadata.
    It runs first outside the claim, so a caller without that right never holds the entry.
    409 with the current lists when another writer holds it, 503 when the claim store is down.
    """
    await authorize()
    try:
        async with fact_claim(fact_id):
            yield await authorize()
    except FactBusy:
        current = await authorize()
        detail = {"message": BUSY, "visibility": current.get("visibility")}
        detail.update({name: decode_id_list(current.get(name)) for name in LIST_KEYS})
        raise HTTPException(status_code=409, detail=detail) from None
    except FactClaimUnavailable:
        raise HTTPException(status_code=503, detail=UNAVAILABLE) from None


async def change_stored_metadata(
    redis_client: Any, fact_id: str, change: Callable[[Dict], Any], *, create: bool = False
) -> bool:
    """Apply *change* to the metadata Redis holds and write it, inside the claim; ``False`` when not written.

    *change* edits the dict in place and returns ``False`` to leave the entry alone. An entry without
    metadata is skipped unless *create*. Raises ``FactNotWritten``.
    """
    key = f"fact:{fact_id}"
    async with fact_claim(fact_id):
        raw = await asyncio.to_thread(redis_client.hget, key, "metadata")
        metadata = json.loads(raw) if raw else ({} if create else None)
        if metadata is None or change(metadata) is False:
            return False
        await claimed_write(redis_client.hset, key, "metadata", json.dumps(metadata))
        return True


def under_fact_claim(update_fact: Callable[..., Awaitable[Dict]]) -> Callable[..., Awaitable[Dict]]:
    """Run ``update_fact`` inside the entry's claim.

    A refusal is an error answer flagged ``busy`` or ``unavailable``; nothing was written.
    """

    @functools.wraps(update_fact)
    async def claimed(
        self, fact_id: str, content: str | None = None, metadata: Dict | None = None, *, touch: bool = True
    ) -> Dict:
        try:
            async with fact_claim(fact_id):
                update = update_fact(self, fact_id, content, metadata, touch=touch)
                return await finish_through_cancel(update, name="knowledge entry update")  # claim held to its end
        except FactNotWritten as refused:
            return {**fact_refusal(refused), "fact_id": fact_id}

    return claimed


def deleting_under_claim(delete: Callable[..., Awaitable[Dict]]) -> Callable[..., Awaitable[Dict]]:
    """Run a delete of one entry inside the entry's claim, so no change of it runs at the same time.

    A caller that already holds the claim re-enters it. A refusal is an error answer flagged ``busy`` or
    ``unavailable``; the entry was not deleted.
    """

    @functools.wraps(delete)
    async def claimed(self, fact_id: str, *args: Any, **kwargs: Any) -> Dict:
        try:
            async with fact_claim(fact_id):
                return await delete(self, fact_id, *args, **kwargs)
        except FactNotWritten as refused:
            answer = {**fact_refusal(refused), "fact_id": fact_id}
            return {**answer, "message": f"Not deleted. {refused.reason}"}

    return claimed
