# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Read-only scans for facts that maintenance may remove: duplicates, lost source files, deleted chats.

Moved out of ``api/knowledge_maintenance.py`` so that the report routes and the approved deletion
(``services.kb_maintenance_delete_action``) judge a fact with the same code (#21383). Nothing here deletes.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path as PathLib

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from constants.threshold_constants import CategoryDefaults
from knowledge.fact_stream import scan_fact_keys
from knowledge.ownership_index import OWNER_KEYS, OWNERSHIP_KEYS
from knowledge.quarantine import not_quarantined
from knowledge.search_filters import parse_fact_metadata
from knowledge.serving import is_servable

logger = get_logger(__name__)

PRESENT, GONE, UNCHECKED = "present", "gone", "unchecked"
#: Why a fact is left when its source file could be neither found nor ruled out.
NOT_CHECKED = "not checked: the source file could be neither found nor ruled out"


def _not_seen(keys: list, seen: set) -> list:
    """The *keys* met for the first time: a Redis SCAN may return one key twice in a pass (#21383)."""
    fresh = [key for key in dict.fromkeys(keys) if key not in seen]
    seen.update(fresh)
    return fresh


def process_fact_metadata(metadata_str, fact_key, stored_at) -> dict | None:
    """Process fact metadata and extract grouping info (Issue #315: extracted).

    Returns:
        Dict with fact info if valid, None if invalid
    """
    # Decode key if it's bytes
    fact_key = decode_redis_value(fact_key)

    if not metadata_str:
        return None

    metadata = parse_fact_metadata(fact_key, metadata_str, strict=True)  # #18220: a bad fact is skipped
    if metadata is None:
        return None
    hit = {"metadata": metadata}
    return {
        "served": is_servable(hit) and not_quarantined(hit),
        "pinned": bool(metadata.get("important") or metadata.get("preserve")),
        "fact_id": metadata.get("fact_id", fact_key.split(":")[1]),
        "fact_key": fact_key,
        "created_at": str(
            metadata.get("timestamp") or metadata.get("created_at") or decode_redis_value(stored_at) or ""
        ),
        "category": metadata.get("category", CategoryDefaults.UNKNOWN),
        "title": metadata.get("title", "unknown"),
        "owner": [metadata.get(key) for key in (*OWNER_KEYS, *OWNERSHIP_KEYS, "board_id")],
    }


def _group_fact_by_category_title(fact_info: dict, fact_groups: dict) -> None:
    """Group by category and title within one owner and scope; an untitled fact is nobody's copy (#21383)."""
    title = str(fact_info["title"] or "").strip()
    if title in ("", "unknown"):
        return
    group_key = json.dumps([fact_info["category"], title, fact_info["owner"]], default=str)
    fact_groups.setdefault(group_key, []).append(fact_info)


async def scan_all_facts(kb) -> tuple[dict, int]:
    """Scan all facts and group by category+title (Issue #398: extracted).

    Returns:
        Tuple of (fact_groups dict, total_facts count)
    """
    fact_groups: dict = {}
    cursor = 0
    total_facts = 0
    seen: set = set()

    while True:

        def _scan_and_fetch():
            cur, scanned_keys = scan_fact_keys(kb.redis_client, cursor, 100)
            scanned_keys = _not_seen(scanned_keys, seen)
            if not scanned_keys:
                return cur, [], []
            pipe = kb.redis_client.pipeline()
            for key in scanned_keys:
                pipe.hmget(key, "metadata", "timestamp", "content")
            return cur, scanned_keys, pipe.execute()

        cursor, keys, results = await asyncio.to_thread(_scan_and_fetch)

        for key, (metadata_str, stored_at, content) in zip(keys, results):
            fact_info = process_fact_metadata(metadata_str, key, stored_at)
            if fact_info:
                fact_info["content"] = decode_redis_value(content) if content else ""
                _group_fact_by_category_title(fact_info, fact_groups)
                total_facts += 1

        if cursor == 0:
            break

    return fact_groups, total_facts


def _oldest_first(fact: dict) -> tuple:
    """By stored time; one with no stored time is taken as the newest."""
    return (not fact["created_at"], fact["created_at"], fact["fact_id"])


def _kept_and_later(facts: list) -> tuple[dict | None, list]:
    """The oldest served entry of a group, and every other one; ``None`` when no entry is served."""
    ordered = sorted(facts, key=_oldest_first)
    kept = next((f for f in ordered if f["served"]), None)
    return kept, [f for f in ordered if kept is None or f["fact_key"] != kept["fact_key"]]


def find_duplicates_in_groups(fact_groups: dict) -> tuple[list, list]:
    """Find duplicates in fact groups, keep the oldest served one (Issue #398: extracted).

    A duplicate is another entry of its group whose content is the same as the kept one's, unless it is marked
    important or preserved. One with the same title and other content is only counted
    (``differing_content_count``). A group with no served entry is left alone (#21383).

    Returns:
        Tuple of (duplicates_found list, facts_to_delete list)
    """
    duplicates_found = []
    facts_to_delete = []

    for facts in fact_groups.values():
        kept_fact, others = _kept_and_later(facts)
        if kept_fact is None:
            continue
        copies = [f for f in others if f["content"] == kept_fact["content"] and not f["pinned"]]
        if not copies:
            continue

        duplicates_found.append(
            {
                "category": kept_fact["category"],
                "title": kept_fact["title"],
                "total_copies": len(copies) + 1,
                "kept_fact_id": kept_fact["fact_id"],
                "kept_created_at": kept_fact["created_at"],
                "removed_count": len(copies),
                "removed_fact_ids": [f["fact_id"] for f in copies],
            }
        )

        facts_to_delete.extend([f["fact_key"] for f in copies])

    return duplicates_found, facts_to_delete


def count_differing_copies(fact_groups: dict) -> int:
    """How many entries share a title with the kept one but not its content."""
    total = 0
    for facts in fact_groups.values():
        kept_fact, others = _kept_and_later(facts)
        if kept_fact is not None:
            total += sum(1 for f in others if f["content"] != kept_fact["content"])
    return total


def source_file_state(file_path) -> str:
    """:data:`GONE` only for a definite "not found" inside a folder that still holds other entries.

    Anything else that is not found is :data:`UNCHECKED`: a relative path (its root is not recorded), a link, a
    path that cannot be read, and a holding folder that is missing or empty, as an unmounted volume leaves it.
    """
    try:
        path = PathLib(file_path)
        if not path.is_absolute():
            return UNCHECKED
        try:
            path.stat()
            return PRESENT
        except FileNotFoundError:
            if path.is_symlink():
                return UNCHECKED
        with os.scandir(path.parent) as entries:
            return GONE if next(entries, None) is not None else UNCHECKED
    except (OSError, ValueError, TypeError) as e:
        logger.warning("Source file path could not be checked: %s", type(e).__name__)
        return UNCHECKED


def check_orphaned_fact(key: str, metadata_str) -> tuple:
    """
    Check if a fact is orphaned (source file doesn't exist).

    Returns:
        Tuple of (is_file_based, is_orphaned, info). ``info`` describes an orphan, or a fact whose file could not
        be checked (``is_orphaned`` False); otherwise None.
    """
    if not metadata_str:
        return False, False, None

    metadata = parse_fact_metadata(decode_redis_value(key), metadata_str, strict=True)  # #18220
    if metadata is None:
        return False, False, None

    file_path = metadata.get("file_path")
    if not file_path:
        return False, False, None

    state = source_file_state(file_path)
    if state == PRESENT:
        return True, False, None
    info = {
        "fact_id": metadata.get("fact_id"),
        "fact_key": key,
        "title": metadata.get("title", "Unknown"),
        "category": metadata.get("category", "Unknown"),
        "file_path": file_path,
        "source": metadata.get("source", "Unknown"),
    }
    return True, state == GONE, info


def _process_orphan_batch(keys: list, results: list) -> tuple:
    """
    Process a batch of facts and identify orphans.

    Returns:
        Tuple of (file_based_count, orphaned_facts_list, not_checked_list)
    """
    file_based_count = 0
    orphaned_facts: list = []
    not_checked: list = []

    for key, metadata_str in zip(keys, results):
        key = decode_redis_value(key)
        is_file_based, is_orphan, info = check_orphaned_fact(key, metadata_str)

        if is_file_based:
            file_based_count += 1
        if info:
            (orphaned_facts if is_orphan else not_checked).append(info)

    return file_based_count, orphaned_facts, not_checked


def scan_redis_for_orphans(redis_client) -> tuple:
    """
    Scan Redis for orphaned facts (file-based facts with missing source files). Issue #620.

    Args:
        redis_client: Redis client instance

    Returns:
        Tuple of (total_checked, orphaned_facts_list, not_checked_list)
    """
    orphaned_facts = []
    not_checked = []
    cursor = 0
    total_checked = 0
    seen: set = set()

    while True:
        cursor, keys = scan_fact_keys(redis_client, cursor, 100)
        keys = _not_seen(keys, seen)
        if not keys:
            if cursor == 0:
                break
            continue

        pipe = redis_client.pipeline()
        for key in keys:
            pipe.hget(key, "metadata")
        results = pipe.execute()

        batch_checked, batch_orphans, batch_unchecked = _process_orphan_batch(keys, results)
        total_checked += batch_checked
        orphaned_facts.extend(batch_orphans)
        not_checked.extend(batch_unchecked)

        if cursor == 0:
            break

    return total_checked, orphaned_facts, not_checked


def parse_stored_metadata(fact_data: dict, fact_key) -> dict | None:
    """Parse metadata from fact data, handling bytes/str and JSON parsing."""
    metadata_str = fact_data.get(b"metadata") or fact_data.get("metadata")
    if not metadata_str:
        return None

    return parse_fact_metadata(decode_redis_value(fact_key), metadata_str, strict=True)  # #18220


def build_orphan_fact_info(key, fact_data: dict, metadata: dict, source_session_id: str) -> dict:
    """Build orphan fact information dictionary."""
    fact_key = decode_redis_value(key)
    fact_id = fact_key.replace("fact:", "")

    content = fact_data.get(b"content") or fact_data.get("content", b"")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")

    return {
        "fact_id": fact_id,
        "fact_key": fact_key,
        "session_id": source_session_id,
        "content_preview": content[:200] + ("..." if len(content) > 200 else ""),
        "category": metadata.get("category", CategoryDefaults.UNKNOWN),
        "created_at": metadata.get("created_at"),
        "important": metadata.get("important", False),
        "preserve": metadata.get("preserve", False),
    }


def scan_redis_for_session_orphans(redis_client, existing_session_ids: set) -> tuple:
    """
    Scan Redis for session-orphan facts.

    Args:
        redis_client: Redis client for scanning
        existing_session_ids: Set of valid session IDs

    Returns:
        Tuple of (total_checked, total_with_session, orphaned_facts, session_stats)
    """
    orphaned_facts = []
    session_stats: dict[str, int] = {}  # session_id -> count
    cursor = 0
    total_checked = 0
    total_with_session = 0
    seen: set = set()

    while True:
        cursor, keys = scan_fact_keys(redis_client, cursor, 100)
        keys = _not_seen(keys, seen)
        if not keys:
            if cursor == 0:
                break
            continue

        # Use pipeline for batch metadata fetch
        pipe = redis_client.pipeline()
        for key in keys:
            pipe.hgetall(key)
        results = pipe.execute()

        for key, fact_data in zip(keys, results):
            if not fact_data:
                continue

            total_checked += 1
            metadata = parse_stored_metadata(fact_data, key)
            if not metadata:
                continue

            source_session_id = metadata.get("source_session_id")
            if not source_session_id:
                continue

            total_with_session += 1

            # Check if this session still exists
            if source_session_id not in existing_session_ids:
                orphaned_facts.append(build_orphan_fact_info(key, fact_data, metadata, source_session_id))
                session_stats[source_session_id] = session_stats.get(source_session_id, 0) + 1

        if cursor == 0:
            break

    return total_checked, total_with_session, orphaned_facts, session_stats
