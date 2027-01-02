# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Streaming read of ``fact:*`` hashes so pagination counts eligible facts, not raw keys (#20866).

``get_all_facts`` used to materialise the whole keyspace, slice it by ``offset``/``limit`` and only then
drop other-collection and quarantined facts, so a page could come back short while eligible facts existed
beyond the window. :func:`stream_facts` yields the facts that survive the filters, one batch of hashes at a
time, so the caller can stop scanning as soon as ``offset + limit`` eligible facts are in hand.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator, Callable, Dict, List

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.fact_key_families import fact_keys_only, is_fact_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once, reset_log_once
from knowledge.fact_redis_codec import _decode_redis_hash
from knowledge.provenance import reserved_provenance_keys
from knowledge.quarantine import not_quarantined
from knowledge.serving import not_superseded

logger = get_logger(__name__)
FACT_KEY_PATTERN = "fact:*"
_EXEMPTION_LOG_KEY = "retention-exemption-rules-unloadable"
#: A value outside 1..10,000 is limited to that range, and a warning says so: Redis refuses a scan with 0.
FACT_SCAN_BATCH_SIZE: int = env_int_clamped("AUTOBOT_FACT_SCAN_BATCH_SIZE", 200, 1, 10_000)

FactProcessor = Callable[[Any, Any, "str | None"], "Dict[str, Any] | None"]


def retention_exemption_rules() -> str:
    """The Claude-memory ``category`` the retention exemption keys on.

    The importer module is imported lazily (it pulls the PII pipeline). If that import fails the error is logged at
    WARNING once per process and RE-RAISED: silently treating "memory" as "not memory" would let retention delete
    Claude-memory facts the owner wants kept, so the retention task aborts its run on this error instead.
    The connectors-package import returns nothing (connector facts are classified by ``document_origin``) but
    still gates loading: if it fails the rules count as unloadable.
    """
    try:
        import knowledge.connectors.base  # noqa: F401  (load gate only)
        from knowledge.claude_memory_importer import CATEGORY
    except ImportError:
        log_once(
            logger,
            logging.WARNING,
            _EXEMPTION_LOG_KEY,
            "Retention exemption rules cannot be loaded; retention will not delete",
            exc_info=True,
        )
        raise
    reset_log_once(logger, _EXEMPTION_LOG_KEY)  # a later outage logs again
    return CATEGORY


def is_retention_exempt(raw_metadata: Any) -> bool:
    """True for a fact that age-based retention must keep (owner decision 2026-11-27, #17530).

    Claude-memory facts and connector-synced facts are exempt. Read from ``metadata``, not the id: ids come from
    several builders (``claude_code_memory:<owner>:<slug>``, ``<type>:<connector>:file:<id>``, ``ext:``/``stream:``
    and a connector's own source ids), but every connector write goes through ``_ingest_content``, which stamps
    its connector origin (read via ``document_origin``), and the importer stamps ``category`` (``CATEGORY``). That
    covers ``ext:`` and ``stream:`` facts too, since the external adapter ingests through the same path. One
    predicate for the retention task and the admin count, so the count excludes exactly what retention keeps.
    No other write can set those values: ``knowledge.write_scope`` drops them (#22348). A crawl that a person asked
    for goes through the connector path too, so its pages are exempt as well; #24001 asks whether they should be.

    Fail-safe direction: if the rules cannot be loaded (:func:`retention_exemption_rules`) this raises
    ``ImportError`` rather than answering "not exempt" -- an unloadable memory rule must never become a deletion.
    """
    retention_exemption_rules()

    if isinstance(raw_metadata, (bytes, str)):
        try:
            raw_metadata = json.loads(raw_metadata)
        except ValueError:
            return False
    meta = raw_metadata if isinstance(raw_metadata, dict) else {}
    return bool(reserved_provenance_keys(meta))


def scan_fact_keys(client: Any, cursor: Any, count: int) -> "tuple[Any, List[Any]]":
    """One sync ``SCAN`` step over ``fact:*``: ``(next_cursor, fact-hash keys only)``."""
    next_cursor, keys = client.scan(cursor, match=FACT_KEY_PATTERN, count=count)
    return next_cursor, fact_keys_only(keys)


async def _read_batch(redis: Any, keys: List[Any]) -> List[Any]:
    """Fetch the hashes of *keys* in one round trip."""
    pipeline = redis.pipeline()
    for key in keys:
        pipeline.hgetall(key)
    return await pipeline.execute()


def _eligible(keys: List[Any], rows: List[Any], process: FactProcessor, collection, keep_held: bool):
    """The facts of one batch that pass the collection filter.

    Unless *keep_held*, they must also pass quarantine and supersession.
    """
    for key, row in zip(keys, rows):
        fact = process(key, row, collection)
        if fact and (keep_held or (not_quarantined(fact) and not_superseded(fact))):
            yield fact


async def stream_facts(
    redis: Any,
    process: FactProcessor,
    collection: str | None,
    include_quarantined: bool,
    batch_size: int | None = None,
) -> AsyncIterator[Dict[str, Any]]:
    """Yield eligible facts lazily; the Redis scan advances only as the consumer asks for more."""
    batch_size = batch_size or FACT_SCAN_BATCH_SIZE
    batch: List[Any] = []
    async for key in redis.scan_iter(match=FACT_KEY_PATTERN, count=batch_size):
        if not is_fact_key(key):
            continue
        batch.append(key)
        if len(batch) >= batch_size:
            for fact in _eligible(batch, await _read_batch(redis, batch), process, collection, include_quarantined):
                yield fact
            batch = []
    if batch:
        for fact in _eligible(batch, await _read_batch(redis, batch), process, collection, include_quarantined):
            yield fact


async def collect_facts(stream: AsyncIterator[Dict[str, Any]], offset: int, limit: int | None) -> List[Dict[str, Any]]:
    """Skip *offset* and take *limit* facts from the eligible stream; stop reading once satisfied."""
    facts: List[Dict[str, Any]] = []
    skipped = 0
    async for fact in stream:
        if limit is not None and len(facts) >= limit:
            break
        if skipped < offset:
            skipped += 1
            continue
        facts.append(fact)
        if limit is not None and len(facts) >= limit:
            break
    return facts


async def get_facts_page(
    kb: Any, cursor: int = 0, count: int = 100, collection: str | None = None
) -> tuple[int, List[Dict[str, Any]]]:
    """One SCAN step over the ``fact:<id>`` hashes: ``(next_cursor, eligible facts)``; cursor 0 means done (#17530).

    Every fact the step touched is returned, so the cursor never advances past a fact the caller did not get.
    Quarantined facts are excluded, as in ``get_all_facts``. A fact is ``{fact_id, content, metadata, timestamp}``.
    """
    kb.ensure_initialized()
    redis = kb.redis()
    next_cursor, raw = await redis.scan(cursor=cursor, match=FACT_KEY_PATTERN, count=count)
    keys = fact_keys_only(raw)
    rows = await _read_batch(redis, keys) if keys else []
    return int(next_cursor), list(_eligible(keys, rows, kb._process_fact_data, collection, False))


async def facts_page_by_id(
    redis: Any, fact_ids: List[str], keep: Callable[[Dict[str, Any]], bool], offset: int, limit: int
) -> "tuple[List[Dict[str, Any]], int]":
    """The page of the servable facts among *fact_ids* that *keep* accepts, in the order given, and their total.

    *keep* gets the decoded hash. The hashes are read in batches and only the page is held.
    """
    page: List[Dict[str, Any]] = []
    total = 0
    for start in range(0, len(fact_ids), FACT_SCAN_BATCH_SIZE):
        batch = fact_ids[start : start + FACT_SCAN_BATCH_SIZE]
        rows = await _read_batch(redis, [f"fact:{fact_id}" for fact_id in batch])
        for fact_id, row in zip(batch, rows, strict=True):
            if not row:
                continue
            decoded = _decode_redis_hash(row)
            fact = {"id": fact_id, "content": decoded.get("content", ""), "metadata": decoded["_parsed_metadata"]}
            if not_quarantined(fact) and not_superseded(fact) and keep(decoded):
                if offset <= total < offset + limit:
                    page.append(fact)
                total += 1
    return page, total
