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

from typing import Any, AsyncIterator, Awaitable, Callable, Sequence

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.category_keys import FACTS_KEY, QUARANTINED_KEY
from knowledge.category_quarantine import remove_from_category

logger = get_logger(__name__)

#: Ids read from a category set, checked against Redis and the durable store, per round trip.
SWEEP_BATCH_SIZE = env_int_clamped("AUTOBOT_CATEGORY_STALE_SWEEP_BATCH", 500, 1, 10000)

#: Reports which of the given ids have a durable ``knowledge_facts`` row (ids only, one query per batch).
DurableExisting = Callable[[Sequence[str]], Awaitable[set[str]]]


async def durable_ids_present(fact_ids: Sequence[str]) -> set[str]:
    """The ids the durable fact store holds; the one durable check this sweep uses."""
    from knowledge import fact_store  # lazy: see fact_projection's note on importing the store

    return await fact_store.existing_fact_ids(fact_ids)


async def _category_ids(redis: Any) -> list[str]:
    """Every category id that has a fact set or a quarantine index key."""
    found: set[str] = set()
    for template in (FACTS_KEY, QUARANTINED_KEY):
        async for key in redis.scan_iter(match=template.format("*"), count=200):
            found.add(decode_redis_value(key).split(":", 2)[2])
    return sorted(found)


async def _member_batches(redis: Any, category_id: str) -> AsyncIterator[list[str]]:
    """The category's fact-set and quarantine-index ids, read with SSCAN in batches of ``SWEEP_BATCH_SIZE``."""
    for template in (FACTS_KEY, QUARANTINED_KEY):
        batch: list[str] = []
        async for member in redis.sscan_iter(template.format(category_id), count=SWEEP_BATCH_SIZE):
            batch.append(decode_redis_value(member))
            if len(batch) >= SWEEP_BATCH_SIZE:
                yield batch
                batch = []
        if batch:
            yield batch


async def _gone_from_both(redis: Any, fact_ids: Sequence[str], durable_exists: DurableExisting) -> list[str]:
    """The ids with no ``fact:{id}`` hash AND no durable row; a durable row keeps its id. One pipeline per batch."""
    stale: list[str] = []
    for start in range(0, len(fact_ids), SWEEP_BATCH_SIZE):
        batch = list(fact_ids[start : start + SWEEP_BATCH_SIZE])
        pipe = redis.pipeline(transaction=False)
        for fact_id in batch:
            pipe.exists(f"fact:{fact_id}")
        hashed = await pipe.execute()
        missing = [f for f, found in zip(batch, hashed) if not found]
        if missing:
            durable = await durable_exists(missing)
            stale.extend(f for f in missing if f not in durable)
    return stale


async def find_stale_ids(redis: Any, durable_exists: DurableExisting = durable_ids_present) -> dict[str, list[str]]:
    """``{category_id: [fact ids]}`` of ids absent from both the Redis hash and the durable store. Read-only.

    Bounded: a category's sets are scanned and checked ``SWEEP_BATCH_SIZE`` ids at a time. A durable-store
    failure propagates: "could not look" is never reported as "nothing stale".
    """
    stale: dict[str, list[str]] = {}
    for category_id in await _category_ids(redis):
        found: set[str] = set()
        async for batch in _member_batches(redis, category_id):
            found.update(await _gone_from_both(redis, batch, durable_exists))
        if found:
            stale[category_id] = sorted(found)
    return stale


async def drop_stale_ids(
    redis: Any, category_id: str, fact_ids: list[str], durable_exists: DurableExisting = durable_ids_present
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
