# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What Redis holds beside a fact's hash, and the one way a change to a stored fact is saved (#24338).

The row is the fact (``autobot_shared/store_authority.py``). A change goes through ``update_fact``, row first; a
change written to the hash alone is lost when the entries are rebuilt from the rows, and was never in the row.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable

from autobot_shared.content_digest import fact_dedup_key
from autobot_shared.redis_utils import decode_redis_value
from knowledge.fact_claim import claimed_write, raise_refusal
from knowledge.ownership_index import index_ownership
from knowledge.vector_metadata_sync import SEARCH_BEHIND


async def write_fact_entries(
    kb: Any, fact_id: str, metadata: Dict[str, Any], hashed: str, *, only_missing: bool = False
) -> None:
    """The lookup entries and lists of a fact. With *only_missing* a lookup entry that leads elsewhere stays."""
    kept = {"nx": True} if only_missing else {}
    await asyncio.to_thread(kb.redis_client.set, "content_hash:%s" % fact_dedup_key(hashed), fact_id, **kept)
    if "unique_key" in metadata:
        unique_key_name = "unique_key:man_page:%s" % metadata["unique_key"]
        await asyncio.to_thread(kb.redis_client.set, unique_key_name, fact_id, **kept)

    # Issue #547: Track session-fact relationship for orphan cleanup
    if source_session_id := metadata.get("source_session_id"):
        await kb._track_session_fact_relationship(source_session_id, fact_id)

    # Issue #688: Track ownership indexes for user-based access control
    owner_id = metadata.get("owner_id") or metadata.get("user_id")
    if getattr(kb, "ownership_manager", None):  # #16685: the base sets it to None
        await index_ownership(kb.ownership_manager, fact_id, metadata)  # #16663 org/group, #16693 SYSTEM
    elif owner_id:
        # Issue #689: Fallback simple tracking when ownership manager is not initialized
        await asyncio.to_thread(kb.redis_client.sadd, "user:facts:%s" % owner_id, fact_id)


async def write_fact_hash(
    redis_client: Any, key: str, decoded: Dict[str, Any], metadata: Dict[str, Any], *, keep_text: bool
) -> None:
    """Write an updated fact's hash. With *keep_text* its text and time are only filled in where missing.

    What was read may by now be behind a store of the same fact, and putting it back would undo that (#24338).
    """
    text = {"content": decoded["content"], "timestamp": decoded.get("timestamp", "")}
    mapping = {"metadata": json.dumps(metadata), **({} if keep_text else text)}
    await asyncio.to_thread(redis_client.hset, key, mapping=mapping)
    for field, value in text.items() if keep_text else ():
        await asyncio.to_thread(redis_client.hsetnx, key, field, value)


async def add_missing_projection(kb: Any, fact_id: str, content: str, metadata: Dict[str, Any]) -> None:
    """Add what Redis lacks of the fact in this row; the text, metadata and time of its hash stay as they are.

    Only a fact without them gets them from the row. The lookup entries and lists follow what the hash holds, since
    that is what is served: a hash can differ from its row where a change reached only the hash.
    """
    key = "fact:%s" % fact_id
    now = datetime.now(tz=timezone.utc).isoformat()
    for field, value in (("content", content), ("metadata", json.dumps(metadata)), ("timestamp", now)):
        await asyncio.to_thread(kb.redis_client.hsetnx, key, field, value)
    held = await asyncio.to_thread(kb.redis_client.hmget, key, ["content", "metadata"])
    stored_content, stored_metadata = (decode_redis_value(value) for value in held)
    try:
        metadata = json.loads(stored_metadata)
    except (TypeError, ValueError):
        pass  # unreadable: the row's metadata names the lists
    await write_fact_entries(kb, fact_id, metadata, stored_content or content, only_missing=True)


def is_saved(result: Dict[str, Any]) -> bool:
    """Whether ``update_fact``'s *result* says the change is saved, if with search left behind (``search_stale``)."""
    return result.get("status") == "success" or bool(result.get("search_stale"))


def with_search_note(answer: Dict[str, Any], behind: Any) -> Dict[str, Any]:
    """*answer*, saying also that search is not updated when *behind* is true or names anything."""
    if behind:
        answer["search_stale"] = True
        answer["message"] = " ".join(filter(None, [answer.get("message"), SEARCH_BEHIND]))
    return answer


async def save_fact_change(kb: Any, fact_id: str, metadata: Dict[str, Any]) -> bool:
    """Merge *metadata* into the fact through ``update_fact``, leaving ``updated_at``; raises when not saved.

    ``True`` when it is saved and search is not updated. Raises ``FactNotWritten`` when the claim was refused.
    """
    result = await kb.update_fact(fact_id, metadata=metadata, touch=False)
    raise_refusal(result)
    if not is_saved(result):
        raise ValueError("Fact %s not found or not saved" % fact_id)
    return bool(result.get("search_stale"))


async def file_under_tags(redis_client: Any, fact_id: str, before: Iterable[str], after: Iterable[str]) -> None:
    """Move the fact from the sets of the tags *before* to those of the tags *after*; inside the entry's claim."""
    old, new = set(before), set(after)
    for tag in sorted(new):
        await claimed_write(redis_client.sadd, f"tag:{tag}", fact_id)
    for tag in sorted(old - new):
        await claimed_write(redis_client.srem, f"tag:{tag}", fact_id)
