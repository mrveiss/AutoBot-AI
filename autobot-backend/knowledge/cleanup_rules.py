# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a knowledge clean-up may remove, and how it repairs metadata.

Every rule names what may go; anything it cannot establish stays. An entry that is held (in quarantine, or waiting
for a person to review it or to approve its removal), an entry retention keeps (connector and Claude-memory entries)
and an entry whose metadata cannot be read stay.

Duplicates: the same text, and the same in everything a search or a read filters on and in where it comes from. A part
of a document and a source's own copy are no duplicates. Gone files: only what the documentation indexer stamped, and
only below a base that can be read.
Empty: blank both in Redis and in the stored row.
Repair: metadata that cannot be read is restored from the entry's row, never emptied.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Tuple

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.chunk_identity import DOC_SOURCE
from knowledge.fact_claim import FactNotWritten, fact_claim
from knowledge.fact_delete import CleanupTally, after_deleting, is_held_back
from knowledge.fact_entries import add_missing_projection, write_fact_hash
from knowledge.fact_stream import is_retention_exempt, scan_fact_keys
from knowledge.ownership_index import OWNER_KEYS, OWNERSHIP_KEYS
from knowledge.provenance import document_origin, is_from_connector
from knowledge.quarantine import COLLECTION_FIELD
from knowledge.serving import SERVING_MARK_FIELDS
from knowledge.source_copies import WATCH_SOURCE, is_own_copy
from knowledge.source_file import FILE_MISSING, is_file_entry, root_problem, source_file_state
from knowledge.utils import decode_id_list

logger = get_logger(__name__)

#: Metadata only a part of a document, or a document with a name of its own, carries.
_PART_KEYS = ("document_id", "chunk_index", "chunk_count", "total_chunks")

_LIST_KEYS = ("shared_with", "group_ids", "tags")
#: What two entries must share besides their text: every field a search or a read filters on (who owns and reads
#: them, what keeps them out of answers, how a search is narrowed) and where they come from. Not the creation
#: time, by which the oldest is the one kept.
_PLACE_KEYS = tuple(
    key
    for key in dict.fromkeys(
        (
            *OWNER_KEYS,
            *OWNERSHIP_KEYS,
            *SERVING_MARK_FIELDS,
            COLLECTION_FIELD,
            "category",
            "board_id",
            "verified",
            "source",
            "source_session_id",
            "folder_id",
            "file_path",
            "relative_path",
            "unique_key",
            "title",
        )
    )
    if key not in _LIST_KEYS
)


def parsed_metadata(raw: Any) -> Dict[str, Any] | None:
    """The JSON object *raw* holds, else ``None``."""
    try:
        found = json.loads(decode_redis_value(raw) or "")
    except (TypeError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def stored_metadata(raw: Any) -> Dict[str, Any] | None:
    """The metadata a hash states: ``{}`` when it holds none, ``None`` when what it holds cannot be read."""
    return parsed_metadata(raw) if decode_redis_value(raw) else {}


def is_kept(metadata: Dict[str, Any]) -> bool:
    """Held, or a connector's or the Claude-memory importer's entry: no clean-up here takes it."""
    return is_retention_exempt(metadata) or is_from_connector(metadata) or is_held_back({"metadata": metadata})


# ===== Duplicates =====


class _Judged(NamedTuple):
    """One entry as it stands now: its text, what it must share with a copy, and the row."""

    content: str
    place: str
    row: Dict[str, Any]


class Copy(NamedTuple):
    """One of several entries with one text."""

    fact_id: str
    created_at: Any
    metadata: Dict[str, Any]


def _place(metadata: Dict[str, Any]) -> str | None:
    """Who reads the entry and where it is from; ``None`` for an entry that is never treated as a copy."""
    if is_kept(metadata) or is_own_copy(metadata):
        return None
    if any(key in metadata for key in _PART_KEYS) or metadata.get("source") == WATCH_SOURCE:
        return None
    origin = document_origin(metadata)
    readers = [sorted(decode_id_list(metadata.get(key))) for key in _LIST_KEYS]
    return json.dumps([[metadata.get(key) for key in _PLACE_KEYS], readers, origin.leg, origin.reference], default=str)


async def _judged_now(kb: Any, fact_id: str) -> _Judged | None:
    """The entry as its row and its hash hold it now; ``None`` when they differ or either rules it out."""
    from knowledge import fact_store  # lazy, as in fact_projection.py

    row = await fact_store.load_fact(fact_id)  # before the look at the hash: a row is written first
    held = await kb.redis().hmget(f"fact:{fact_id}", ["content", "metadata"])
    content, raw = (decode_redis_value(value) for value in held)
    in_hash = parsed_metadata(raw)
    if row is None or in_hash is None or not content or not content.strip() or content != row["content"]:
        return None
    place = _place(in_hash)
    if place is None or _place({**in_hash, **(row["metadata"] or {})}) != place:
        return None
    return _Judged(content, place, row)


def _scan_texts(redis_client: Any) -> Tuple[int, Dict[Tuple[str, str], List[str]]]:
    """How many entries were read, and the ids that may be copies of each other, by text and place."""
    scanned, found, cursor = 0, {}, 0
    while True:
        cursor, keys = scan_fact_keys(redis_client, cursor, 100)
        pipe = redis_client.pipeline()
        for key in keys:
            pipe.hmget(key, ["content", "metadata"])
        for key, values in zip(keys, pipe.execute() if keys else []):
            content, raw = (decode_redis_value(value) for value in values)
            metadata = parsed_metadata(raw)
            if metadata is None or not content or not content.strip():
                continue
            scanned += 1
            if (place := _place(metadata)) is not None:
                fact_id = decode_redis_value(key).removeprefix("fact:")
                found.setdefault((content_digest(content), place), []).append(fact_id)
        if cursor == 0:
            return scanned, found


async def _oldest_first(kb: Any, fact_ids: List[str]) -> List[Copy]:
    """Those of *fact_ids* that still qualify and have a row with a time, oldest first, ties by id."""
    copies = []
    for fact_id in fact_ids:
        judged = await _judged_now(kb, fact_id)
        if judged is not None and judged.row.get("created_at") is not None:
            metadata = judged.row["metadata"] or {}
            copies.append(Copy(fact_id, judged.row["created_at"], metadata))
    return sorted(copies, key=lambda copy: (copy.created_at, copy.fact_id))


async def duplicate_groups(kb: Any) -> Tuple[int, int, List[List[Copy]]]:
    """``(entries read, distinct text-and-place pairs, groups of copies)``; the first of a group is the one kept."""
    scanned, found = await asyncio.to_thread(_scan_texts, kb.redis_client)
    groups = []
    for fact_ids in found.values():
        if len(fact_ids) > 1 and len(copies := await _oldest_first(kb, sorted(set(fact_ids)))) > 1:
            groups.append(copies)
    return scanned, len(found), groups


async def _delete_copy(kb: Any, fact_id: str, kept_id: str) -> Tuple[Dict[str, Any], Dict[str, Any] | None]:
    """Delete *fact_id* only while *kept_id* is there with the same text and place: the answer and the row."""
    kept, copy = await _judged_now(kb, kept_id), await _judged_now(kb, fact_id)
    if kept is None or copy is None or (kept.content, kept.place) != (copy.content, copy.place):
        return {"status": "changed"}, None
    return await kb.delete_fact_if_unchanged(fact_id, copy.row, _skip_bm25_refresh=True), copy.row


async def delete_duplicates(kb: Any, groups: List[List[Copy]]) -> CleanupTally:
    """Delete all but the first of each group, each judged again under the claim of the one that is kept."""
    removal, asked = CleanupTally(0, [], []), 0
    try:
        for kept, *copies in groups:
            for copy in copies:
                asked += 1
                try:
                    async with fact_claim(kept.fact_id):  # the kept one cannot be deleted or edited meanwhile
                        result, row = await _delete_copy(kb, copy.fact_id, kept.fact_id)
                except FactNotWritten as refused:
                    result, row = {"status": "error", "message": refused.reason}, None
                removal = removal.counting(copy.fact_id, result, row)
    finally:
        after_deleting(kb, removal.deleted + len(removal.incomplete), asked)
    return removal


# ===== Documentation entries whose file is gone =====


def documented_path(metadata: Dict[str, Any] | None) -> str | None:
    """The file a documentation entry names; ``None`` for every entry the indexer did not stamp."""
    if not metadata or metadata.get("source") != DOC_SOURCE:
        return None
    if is_kept(metadata):
        return None
    path = metadata.get("file_path")
    return path if is_file_entry(path) and not Path(path).is_absolute() else None


def base_unreadable(root: Path, paths: List[str]) -> bool:
    """Whether *root*, or a top folder one of *paths* lies in, cannot be listed or holds nothing."""
    tops = {Path(root) / Path(path).parts[0] for path in paths if len(Path(path).parts) > 1}
    return any(root_problem(folder) for folder in (Path(root), *tops))


def file_is_gone(metadata: Dict[str, Any] | None, root: Path) -> bool:
    """Whether a documentation entry's file is missing below a base that can be read."""
    path = documented_path(metadata)
    if path is None or base_unreadable(root, [path]):
        return False
    return source_file_state(path, root) == FILE_MISSING


# ===== Empty entries =====


def _blank(text: Any) -> bool:
    return not (decode_redis_value(text) or "").strip()


async def empty_row(fact_id: str, content: Any, raw_metadata: Any) -> Dict[str, Any] | bool | None:
    """Whether the entry is empty in Redis and in its row, and may go.

    ``False``: it is not empty, or it is kept. ``None``: it is empty and its metadata cannot be read, so it stays.
    Otherwise it may go: its row, or ``True`` when it has none.
    """
    from knowledge import fact_store  # lazy, as in fact_projection.py

    if not _blank(content):
        return False
    row = await fact_store.load_fact(fact_id)
    if row is not None and not _blank(row["content"]):
        return False
    in_hash = stored_metadata(raw_metadata)
    if in_hash is None:
        return None
    if any(is_kept(meta) for meta in (in_hash, (row or {}).get("metadata") or {})):
        return False
    return row if row is not None else True


async def _delete_if_empty(kb: Any, fact_id: str) -> Tuple[Dict[str, Any], Dict[str, Any] | None] | None:
    """Judge and delete one entry inside one claim: the answer and the row, ``None`` when it is not to go."""
    async with fact_claim(fact_id):  # no save can come between the look and the delete
        held = await kb.redis().hmget(f"fact:{fact_id}", ["content", "metadata"])
        found = await empty_row(fact_id, *held)
        if found is False:
            return None
        if found is None:
            return {"status": "error", "message": "The entry's metadata cannot be read."}, None
        row = None if found is True else found
        return await kb.delete_fact_if_unchanged(fact_id, row, _skip_bm25_refresh=True), row


async def delete_empty_entries(kb: Any, fact_ids: List[str]) -> CleanupTally:
    """Delete each of *fact_ids* that is still empty, judged under its claim; what stays for a reason is named."""
    removal = CleanupTally(0, [], [])
    try:
        for fact_id in fact_ids:
            try:
                judged = await _delete_if_empty(kb, fact_id)
            except FactNotWritten as refused:
                judged = {"status": "error", "message": refused.reason}, None
            if judged is not None:
                removal = removal.counting(fact_id, *judged)
    finally:
        after_deleting(kb, removal.deleted + len(removal.incomplete), len(fact_ids))
    return removal


# ===== Metadata that cannot be read =====


async def _restore_entry_metadata(kb: Any, fact_id: str) -> bool | None:
    """Give one entry its row's metadata, inside its claim.

    ``None`` when what Redis holds can be read by now, so nothing is to repair; ``False`` without a row.
    """
    from knowledge import fact_store  # lazy, as in fact_projection.py

    key = f"fact:{fact_id}"
    async with fact_claim(fact_id):
        if stored_metadata(await kb.redis().hget(key, "metadata")) is not None:
            return None
        row = await fact_store.load_fact(fact_id)
        if row is None:
            return False
        created = row.get("created_at")
        text = {"content": row["content"], "timestamp": created.isoformat() if created else ""}
        await write_fact_hash(kb.redis_client, key, text, row["metadata"], keep_text=True)
        await add_missing_projection(kb, fact_id, row["content"], row["metadata"])  # the lists the row names
    return True


async def restore_unreadable_metadata(kb: Any, fact_ids: List[str]) -> Tuple[int, List[str]]:
    """How many of *fact_ids* got their metadata back from their row, and those left as they are."""
    restored, left = 0, []
    for fact_id in fact_ids:
        try:
            done = await _restore_entry_metadata(kb, fact_id)
        except Exception as exc:  # a refused claim, or a row or a store that cannot be read
            logger.warning("Metadata of fact %s not restored: %s", fact_id, type(exc).__name__)
            done = False
        restored += done is True
        if done is False:
            left.append(fact_id)
    return restored, left
