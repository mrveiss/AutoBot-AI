# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vectors whose fact no longer exists: the read-only count, and the removal an approval allows (#23099).

A leftover is an entry whose fact has neither a durable row nor a ``fact:<id>`` hash and does not wait in the
pending vectorization set. An entry is ``[VECTOR, entry id, fact id]``. Nothing is removed here unless
``services.kb_maintenance_delete_action`` calls with entries a person approved.

A fact being written keeps its vector: every writer stores the row before the vector, and the entries are read
before the facts are looked up. An id written again while its old entry is removed is queued to be embedded again.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

from knowledge.maintenance_cleanup import read_in_batches
from knowledge.vector_repair import ABSENT_REFERENCE_VALUES, fact_id_from_metadata
from utils.chroma_paging import METADATA_PAGE_SIZE, iter_collection_pages_sync

LEFTOVER_VECTORS = "leftover_vectors"
VECTOR = "vector"
#: How many ids of each group a report shows.
SAMPLE_IDS = 20


class LeftoverCheckRefused(RuntimeError):
    """The fact store holds none of what the vectors name: no entry can be called a leftover."""


@dataclass
class LeftoverCensus:
    """What the vector collection holds, judged against the facts. Read only."""

    total: int = 0
    leftovers: list[list[str]] = field(default_factory=list)
    unnamed: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)

    def report(self) -> dict:
        groups = {"leftovers": [e[1] for e in self.leftovers], "unnamed": self.unnamed, "waiting": self.waiting}
        counts = {f"{name}_count": len(ids) for name, ids in groups.items()}
        samples = {f"{name}_sample": ids[:SAMPLE_IDS] for name, ids in groups.items()}
        return {"total_entries": self.total, **counts, **samples}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def named_fact(entry_id: str, metadata: Mapping[str, Any] | None) -> str | None:
    """The fact an entry names: ``metadata.fact_id``, else ``document_id``, else its own id; ``None`` for none.

    Only the fact writers' rows are read past ``fact_id``: they go through LlamaIndex, which marks them with
    ``_node_type``. Without either mark another writer may own the entry, and its ``document_id`` is not a fact.
    Their own id names a fact only in the form fact ids are made in.
    """
    meta = metadata or {}
    explicit = str(meta.get("fact_id") or "")
    if explicit not in ABSENT_REFERENCE_VALUES:
        return explicit
    if "_node_type" not in meta:
        return None
    return fact_id_from_metadata(meta) or (entry_id if _is_uuid(entry_id) else None)


def _read_entries(kb: Any) -> dict[str, str | None]:
    """Every entry id of the knowledge base's collection, with the fact it names."""
    collection = kb.vector_store._collection
    found: dict[str, str | None] = {}
    for page in iter_collection_pages_sync(collection.get, page_size=METADATA_PAGE_SIZE, include=["metadatas"]):
        for entry_id, metadata in zip(page["ids"], page["metadatas"], strict=True):
            found[str(entry_id)] = named_fact(str(entry_id), metadata)
    return found


async def _existing_facts(kb: Any, fact_ids: list[str]) -> set[str]:
    """Those with a durable row or a Redis hash. A failed read raises."""
    from knowledge import fact_store

    present: set[str] = set()
    for start in range(0, len(fact_ids), METADATA_PAGE_SIZE):
        present |= await fact_store.existing_fact_ids(fact_ids[start : start + METADATA_PAGE_SIZE])
    hashes = await read_in_batches(kb.redis_client, fact_ids, lambda pipe, i: pipe.exists(f"fact:{i}"))
    return present | {i for i, found in zip(fact_ids, hashes, strict=True) if found}


async def _pending_facts(kb: Any, fact_ids: list[str]) -> set[str]:
    from background_vectorization import PENDING_SET_KEY  # local, as in facts.py: it imports the KB stack

    flags = await read_in_batches(kb.redis_client, fact_ids, lambda pipe, i: pipe.sismember(PENDING_SET_KEY, i))
    return {i for i, pending in zip(fact_ids, flags, strict=True) if pending}


async def _refuse_an_empty_fact_store(present: set[str]) -> None:
    from knowledge import fact_store

    if not present or not await fact_store.count_facts():
        raise LeftoverCheckRefused("the fact store looks empty while vectors name facts; nothing is judged a leftover")


async def leftover_census(kb: Any) -> LeftoverCensus:
    """Count and list the leftovers. Raises when a store cannot be read; never answers "all" for that."""
    if kb.vector_store is None:
        raise RuntimeError("the vector store is not available; nothing was checked")
    entries = await asyncio.to_thread(_read_entries, kb)
    named = sorted({fact_id for fact_id in entries.values() if fact_id is not None})
    present = await _existing_facts(kb, named)
    if named:
        await _refuse_an_empty_fact_store(present)
    pending = await _pending_facts(kb, [i for i in named if i not in present])
    census = LeftoverCensus(total=len(entries))
    for entry_id, fact_id in sorted(entries.items()):
        if fact_id is None:
            census.unnamed.append(entry_id)
        elif fact_id in pending:
            census.waiting.append(entry_id)
        elif fact_id not in present:
            census.leftovers.append([VECTOR, entry_id, fact_id])
    return census


async def _requeue_returned(kb: Any, fact_ids: list[str]) -> None:
    """A fact written under one of these ids while its old entry was removed is embedded again."""
    from background_vectorization import PENDING_SET_KEY

    if back := await _existing_facts(kb, fact_ids):
        await asyncio.to_thread(kb.redis_client.sadd, PENDING_SET_KEY, *sorted(back))


async def remove_leftover_vectors(kb: Any, eligible: list[list[str]], outcome: dict) -> None:
    """Delete exactly the *eligible* entries, then set ``vector_delete_failures`` to the leftovers still stored.

    *eligible* must come from a census made just before. What went through lands in *outcome*.
    """
    ids = [entry_id for _, entry_id, _ in eligible]
    collection = kb.vector_store._collection
    for start in range(0, len(ids), METADATA_PAGE_SIZE):
        batch = ids[start : start + METADATA_PAGE_SIZE]
        await asyncio.to_thread(collection.delete, ids=batch)
        outcome["done"] = outcome["done"] + batch
    await _requeue_returned(kb, sorted({fact_id for _, _, fact_id in eligible}))
    remaining = {entry_id for _, entry_id, _ in (await leftover_census(kb)).leftovers}
    outcome["failed"] = [entry_id for entry_id in ids if entry_id in remaining]
    outcome["done"] = [entry_id for entry_id in ids if entry_id not in remaining]
    before = await kb.settle_vector_delete_failures(len(remaining))
    outcome["counter"] = {"before": before, "after": len(remaining)}
    if outcome["failed"]:
        raise RuntimeError(f"only {len(outcome['done'])} of {len(ids)} approved entries went through")
