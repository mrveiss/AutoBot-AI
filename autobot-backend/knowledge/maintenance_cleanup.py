# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge base's clean-up: empty facts, orphaned tags and broken metadata (#10750 E1, #21383).

Split out of ``bulk.py``. Its reads raise when Redis fails: the answers feed a removal proposal and its execution,
so a failed read must never look like "nothing to remove". Applying touches only an approved list.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Dict

from autobot_shared.content_digest import content_digest
from autobot_shared.fact_key_families import fact_keys_only
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from knowledge.category_quarantine import sync_fact_quarantine
from knowledge.fact_aggregate import invalidate_fact_rows
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_stream import FACT_KEY_PATTERN, FACT_SCAN_BATCH_SIZE

logger = get_logger(__name__)

CLEANUP_KINDS = ("empty_facts", "malformed_metadata", "orphaned_tags")
_RECORD_HOLDS_TEXT = "empty in Redis only: the durable record still holds its text"
_NO_RECORD = "broken metadata and no durable record to rebuild it from"
#: The metadata that decides whether maintenance may remove a fact.
_JUDGED_BY = ("file_path", "source_session_id", "important", "preserve")


async def read_in_batches(redis_client: Any, items: Sequence[str], queue: Callable[[Any, str], Any]) -> list:
    """One pipelined reply per item, a batch at a time; a Redis failure raises."""

    def _read(batch: Sequence[str]) -> list:
        pipe = redis_client.pipeline()
        for item in batch:
            queue(pipe, item)
        return pipe.execute()

    replies: list = []
    for start in range(0, len(items), FACT_SCAN_BATCH_SIZE):
        replies += await asyncio.to_thread(_read, items[start : start + FACT_SCAN_BATCH_SIZE])
    return replies


def _is_broken_json(raw: str) -> bool:
    if not raw.strip():
        return False
    try:
        json.loads(raw)
    except ValueError:
        return True
    return False


def fact_fingerprint(stored: Sequence[Any]) -> str:
    """A digest of the ``content`` and ``metadata`` a fact's hash holds, to tell later whether it is still the same."""
    return content_digest(repr(list(stored)))


def row_fingerprint(row: Dict[str, Any]) -> str:
    """The digest of a fact whose hash is missing: its durable record is all there is of it."""
    return content_digest(repr(["row", row["content"], json.dumps(row["metadata"], sort_keys=True, default=str)]))


def _row_agrees(row: Dict[str, Any] | None, stored: Sequence[Any]) -> bool:
    """Whether the durable *row* says the same as the hash in what decides about a removal; also without a row."""
    if row is None:
        return True
    content, raw = (decode_redis_value(value) if value else "" for value in stored)
    if (row["content"] or "").strip() != content.strip():
        return False
    try:
        shown = json.loads(raw)
    except ValueError:
        return True  # unreadable metadata decides nothing
    return not isinstance(shown, dict) or all(
        (row["metadata"].get(key) or None) == (shown.get(key) or None) for key in _JUDGED_BY
    )


class MaintenanceCleanupMixin:
    """``cleanup()`` for the composed knowledge base."""

    if TYPE_CHECKING:
        redis_client: Any

        async def bulk_delete(self, listed: Mapping[str, str]) -> Dict[str, Any]: ...

        async def delete_fact_if_unchanged(
            self, fact_id: str, checked: Dict[str, Any] | None, *, _skip_bm25_refresh: bool = False
        ) -> dict: ...

        async def delete_tag_globally(self, tag: str) -> Dict[str, Any]: ...

        async def serve_what_is_stored(self, fact_id: str) -> None: ...

        def redis(self) -> Any: ...

    async def delete_fact_as_listed(self, fact_id: str, fingerprint: str) -> dict:
        """Delete the fact only while it is still the one that was listed (#21383).

        A write stores its row before its hash, so the row is read first and has to agree with the hash. The delete
        then names that row, so a write that comes after this look keeps the fact too.
        """
        # Lazy: fact_store brings the database layer with it.
        from knowledge import fact_store

        row = await fact_store.load_fact(fact_id)
        stored = await asyncio.to_thread(self.redis_client.hmget, f"fact:{fact_id}", ["content", "metadata"])
        if any(value is not None for value in stored):
            unchanged = fact_fingerprint(stored) == fingerprint and _row_agrees(row, stored)
        elif row is not None:
            unchanged = row_fingerprint(row) == fingerprint
        else:
            return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
        if not unchanged:
            return {"status": "changed", "fact_id": fact_id}
        return await self.delete_fact_if_unchanged(fact_id, row, _skip_bm25_refresh=True)

    async def fact_fingerprints(self, fact_ids: Sequence[str]) -> Dict[str, str]:
        """The fingerprint of each of these facts that exists now, for a proposal to list; a failed read raises."""
        # Lazy: fact_store brings the database layer with it.
        from knowledge import fact_store

        ids = list(dict.fromkeys(fact_ids))
        pairs = await read_in_batches(
            self.redis_client, ids, lambda pipe, fact_id: pipe.hmget(f"fact:{fact_id}", "content", "metadata")
        )
        found: Dict[str, str] = {}
        for fact_id, pair in zip(ids, pairs):
            if any(value is not None for value in pair):
                found[fact_id] = fact_fingerprint(pair)
            elif (row := await fact_store.load_fact(fact_id)) is not None:
                found[fact_id] = row_fingerprint(row)
        return found

    async def _strict_keys(self, pattern: str) -> list[str]:
        """Every key matching *pattern*, once. Unlike ``_scan_redis_keys_async``, a Redis failure raises."""

        def _scan() -> list[str]:
            found = self.redis_client.scan_iter(match=pattern, count=500)
            return list(dict.fromkeys(decode_redis_value(key) for key in found))

        return await asyncio.to_thread(_scan)

    async def _scan_facts_for_issues(self, remove_empty: bool, fix_metadata: bool) -> tuple[list[str], list[str]]:
        """Scan all fact keys and return (empty_fact_ids, malformed_metadata_fact_ids)."""
        if not (remove_empty or fix_metadata):
            return [], []
        keys = fact_keys_only(await self._strict_keys(FACT_KEY_PATTERN))
        pairs = await read_in_batches(self.redis_client, keys, lambda pipe, key: pipe.hmget(key, "content", "metadata"))
        empty_ids: list[str] = []
        malformed_ids: list[str] = []
        for key, pair in zip(keys, pairs):
            fact_id = key.split(":", 1)[-1]
            content, metadata = (decode_redis_value(value) if value else "" for value in pair)
            if remove_empty and not content.strip():
                empty_ids.append(fact_id)
            if fix_metadata and _is_broken_json(metadata):
                malformed_ids.append(fact_id)
        return empty_ids, malformed_ids

    async def _find_orphaned_tags(self) -> list[str]:
        """Return names of tags that have zero associated facts."""
        keys = await self._strict_keys("tag:*")
        counts = await read_in_batches(self.redis_client, keys, lambda pipe, key: pipe.scard(key))
        return [key.removeprefix("tag:") for key, count in zip(keys, counts) if count == 0]

    async def _leave_to_the_record(
        self, empty_ids: list[str], malformed_ids: list[str]
    ) -> tuple[list[str], list[str], list[dict]]:
        """Hold the Redis findings against the durable rows: what may be removed or rebuilt, and what is left."""
        # Lazy: fact_store brings the database layer with it.
        from knowledge import fact_store

        left: list[dict] = []
        empty: list[str] = []
        for fact_id in empty_ids:
            row = await fact_store.load_fact(fact_id)
            if row is not None and (row["content"] or "").strip():
                left.append({"fact_id": fact_id, "reason": _RECORD_HOLDS_TEXT})
            else:
                empty.append(fact_id)
        rest = [i for i in malformed_ids if i not in set(empty)]  # an empty fact is removed, not repaired
        recorded = await fact_store.existing_fact_ids(rest)
        left += [{"fact_id": i, "reason": _NO_RECORD} for i in rest if i not in recorded]
        return empty, [i for i in rest if i in recorded], left

    async def cleanup_candidates(
        self, remove_empty: bool, remove_orphaned_tags: bool, fix_metadata: bool
    ) -> tuple[list[str], list[str], list[str], list[dict]]:
        """Read only: empty facts, facts whose metadata can be rebuilt, orphaned tags, and the facts left alone."""
        empty_ids, malformed_ids = await self._scan_facts_for_issues(remove_empty, fix_metadata)
        empty_ids, malformed_ids, left = await self._leave_to_the_record(empty_ids, malformed_ids)
        tags = await self._find_orphaned_tags() if remove_orphaned_tags else []
        return empty_ids, malformed_ids, tags, left

    async def _project_keeping_its_time(self, fact_id: str, record: Dict[str, Any]) -> None:
        """``serve_what_is_stored`` with the fact's stored time kept: "keep the oldest" goes by it (#21383)."""
        key = f"fact:{fact_id}"
        stored = await asyncio.to_thread(self.redis_client.hget, key, "timestamp")
        await self.serve_what_is_stored(fact_id)
        if kept := stored or record["metadata"].get("timestamp"):
            await asyncio.to_thread(self.redis_client.hset, key, "timestamp", kept)

    async def _rebuild_from_record(self, fact_id: str) -> bool | None:
        """Project the durable row into Redis again; ``None`` when there is no row. The row is never written."""
        from knowledge import fact_store

        try:
            if (record := await fact_store.load_fact(fact_id)) is None:
                return None
            await self._project_keeping_its_time(fact_id, record)
            # What ``update_fact`` does after it rewrites a hash.
            await sync_fact_quarantine(self.redis(), fact_id)
            stored = await asyncio.to_thread(self.redis_client.hget, f"fact:{fact_id}", "metadata")
            json.loads(stored or "")
        except Exception as exc:
            logger.warning("Metadata of fact %s was not rebuilt: %s", fact_id, type(exc).__name__)
            return False
        finally:
            invalidate_fact_rows(self)
        return True

    async def _apply_cleanup(
        self, empty: Mapping[str, str], malformed_ids: list[str], tags: list[str], done: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        """Apply the fixes to exactly these entries; returns what failed, by kind.

        What went through is added to *done* as it happens, so the caller can name it even if a later step raises.
        """
        failed: dict[str, list[str]] = {kind: [] for kind in CLEANUP_KINDS}
        if empty:
            result = await self.bulk_delete(empty)
            done["empty_facts"].extend(result.get("deleted_ids", []))
            failed["empty_facts"] = result.get("failed_ids", list(empty))
        for fact_id in malformed_ids:
            if (rebuilt := await self._rebuild_from_record(fact_id)) is not None:
                (done if rebuilt else failed)["malformed_metadata"].append(fact_id)
        for tag in tags:
            if await asyncio.to_thread(self.redis_client.scard, f"tag:{tag}"):
                continue  # a fact uses it again
            if (await self.delete_tag_globally(tag)).get("success"):
                done["orphaned_tags"].append(tag)
            elif await asyncio.to_thread(self.redis_client.exists, f"tag:{tag}"):
                failed["orphaned_tags"].append(tag)
        return failed

    async def _apply_approved(
        self,
        found: tuple[list[str], list[str], list[str]],
        approved: Mapping[str, Any],
        done: dict[str, list[str]],
    ) -> Dict[str, Any]:
        """The fixes for what is both found now and approved, with their counts and names."""
        chosen = [[i for i in ids if i in set(approved.get(kind, []))] for kind, ids in zip(CLEANUP_KINDS, found)]
        for kind in CLEANUP_KINDS:
            done.setdefault(kind, [])
        empty, malformed, tags = chosen
        listed = {i: approved["empty_facts"][i] for i in empty}
        failed = await self._apply_cleanup(listed, malformed, tags, done)
        fixes = {
            "empty_facts_removed": len(done["empty_facts"]),
            "orphaned_tags_removed": len(done["orphaned_tags"]),
            "metadata_fixed": len(done["malformed_metadata"]),
        }
        return {"fixes_applied": fixes, "done": done, "failed": failed}

    async def cleanup(
        self,
        remove_empty: bool = True,
        remove_orphaned_tags: bool = True,
        fix_metadata: bool = True,
        dry_run: bool = True,
        approved: Mapping[str, Any] | None = None,
        done: dict[str, list[str]] | None = None,
        # Legacy kwargs — previously accepted; kept for backward compatibility
        remove_orphaned_vectors: bool = True,
        verify_integrity: bool = True,
    ) -> Dict[str, Any]:
        """Clean up the knowledge base.

        Removes empty-content facts and orphaned tags, and rebuilds broken metadata from the durable record
        (``POST /knowledge-maintenance/cleanup``). With ``dry_run`` it only counts. Otherwise ``approved`` is
        required, keyed by :data:`CLEANUP_KINDS` (the empty facts with the fingerprint of each), and nothing outside
        it is touched (#21383); ``done``, when given, is filled with what went through as it happens. The two
        legacy kwargs are accepted and unused.
        """
        try:
            if not dry_run and approved is None:
                return {"status": "error", "message": "Cleanup applies only an approved list of entries"}
            empty_ids, malformed_ids, tags, left = await self.cleanup_candidates(
                remove_empty, remove_orphaned_tags, fix_metadata
            )
            counts = {
                "empty_facts": len(empty_ids),
                "orphaned_tags": len(tags),
                "malformed_metadata": len(malformed_ids),
            }
            report = {"status": "success", "dry_run": dry_run, "issues_found": counts, "left": left[:50]}
            if not dry_run:
                found = (empty_ids, malformed_ids, tags)
                applied = await self._apply_approved(found, approved or {}, {} if done is None else done)
                return {**report, "issues_details": None, **applied}
            details = {
                "empty_fact_ids": empty_ids[:50],
                "orphaned_tag_names": tags[:50],
                "malformed_fact_ids": malformed_ids[:50],
            }
            return {**report, "issues_details": details, "fixes_applied": None}
        except Exception as e:
            logger.error("Cleanup failed: %s", type(e).__name__)
            return {"status": "error", "message": "Cleanup operation failed"}
