# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Category-index ids whose fact is gone from the durable store, and their removal (#22223, part of #21984).

Before #21984 a delete left the fact's id in ``category:facts:{category_id}`` and possibly in
``category:quarantined:{category_id}``. Those two keys are derived indexes, but the category set is the only
record of which category a fact belongs to (the durable row has no ``category_id``). A missing Redis hash can
therefore mean the fact was deleted, or that the Redis projection was lost (#12733), which
``rebuild_fact_projections`` restores; dropping the id in the second case loses its membership for good.

So an id is stale only when its Redis hash is missing AND the durable row is missing. :func:`find_stale_ids`
only reads. :func:`drop_stale_ids` is called only for an approved proposal (``services/category_stale_ids_*``),
re-checks both conditions at that moment, and removes the id from the two derived index keys only: never a
fact hash, a durable row, or the category's own hash.
"""

from typing import Any, Awaitable, Callable

from autobot_shared.logging_manager import get_logger
from knowledge.category_keys import FACTS_KEY, QUARANTINED_KEY
from knowledge.category_quarantine import _text, remove_from_category

logger = get_logger(__name__)

#: Reports whether the durable ``knowledge_facts`` row of an id exists.
DurableExists = Callable[[str], Awaitable[bool]]


async def durable_row_exists(fact_id: str) -> bool:
    """Whether the durable fact store holds *fact_id*; the one durable check this sweep uses."""
    from knowledge import fact_store  # lazy: see fact_projection's note on importing the store

    return await fact_store.load_fact(fact_id) is not None


async def _category_ids(redis: Any) -> list[str]:
    """Every category id that has a fact set or a quarantine index key."""
    found: set[str] = set()
    for template in (FACTS_KEY, QUARANTINED_KEY):
        async for key in redis.scan_iter(match=template.format("*"), count=200):
            found.add(_text(key).split(":", 2)[2])
    return sorted(found)


async def _members(redis: Any, category_id: str) -> list[str]:
    """Ids in the category's fact set or quarantine index, sorted."""
    ids: set[str] = set()
    for template in (FACTS_KEY, QUARANTINED_KEY):
        ids.update(_text(m) for m in await redis.smembers(template.format(category_id)))
    return sorted(ids)


async def _gone_from_both(redis: Any, fact_ids: list[str], durable_exists: DurableExists) -> list[str]:
    """The ids with no ``fact:{id}`` hash AND no durable row; a durable row keeps its id."""
    stale = []
    for fact_id in fact_ids:
        if not await redis.exists(f"fact:{fact_id}") and not await durable_exists(fact_id):
            stale.append(fact_id)
    return stale


async def find_stale_ids(redis: Any, durable_exists: DurableExists = durable_row_exists) -> dict[str, list[str]]:
    """``{category_id: [fact ids]}`` of ids absent from both the Redis hash and the durable store. Read-only.

    A durable-store failure propagates: "could not look" is never reported as "nothing stale".
    """
    stale: dict[str, list[str]] = {}
    for category_id in await _category_ids(redis):
        ids = await _gone_from_both(redis, await _members(redis, category_id), durable_exists)
        if ids:
            stale[category_id] = ids
    return stale


async def drop_stale_ids(
    redis: Any, category_id: str, fact_ids: list[str], durable_exists: DurableExists = durable_row_exists
) -> tuple[list[str], list[str]]:
    """Remove the ids that are STILL gone from both stores from the category's two index keys.

    Returns ``(removed, kept)``. An id whose hash or durable row came back between the proposal and the
    approval is kept. Touches ``category:facts:*`` and ``category:quarantined:*`` only.
    """
    still_gone = set(await _gone_from_both(redis, list(fact_ids), durable_exists))
    for fact_id in fact_ids:
        if fact_id in still_gone:
            await remove_from_category(redis, fact_id, category_id)
    removed = [f for f in fact_ids if f in still_gone]
    return removed, [f for f in fact_ids if f not in still_gone]
