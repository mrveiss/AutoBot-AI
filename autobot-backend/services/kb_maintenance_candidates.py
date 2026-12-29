# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What knowledge maintenance may remove, judged the same way when proposed and when approved (#21383).

A candidate is ``[kind, id, fingerprint]``. The fingerprint is a digest of the fact's stored content and metadata,
so a fact that changed between the proposal and the approval is told apart from the one the approver saw. For a
leftover vector (``services.kb_leftover_vectors``) it is the id of the missing fact.
Everything here is read only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from autobot_shared.content_digest import content_digest
from chat_history.gone_chats import chat_is_gone, judging_chat_manager
from knowledge.maintenance_cleanup import read_in_batches
from services.kb_leftover_vectors import LEFTOVER_VECTORS, leftover_census
from services.knowledge.maintenance_scans import (
    NOT_CHECKED,
    find_duplicates_in_groups,
    scan_all_facts,
    scan_redis_for_orphans,
    scan_redis_for_session_orphans,
)

ORPHANS = "orphans"
SESSION_ORPHANS = "session_orphans"
DUPLICATES = "duplicates"
CLEANUP = "cleanup"

#: The entry kinds. All but the last two delete a fact.
FACT = "fact"
EMPTY_FACT = "empty_fact"
MALFORMED = "malformed_metadata"
TAG = "orphaned_tag"

#: The options each operation's selector carries, all booleans.
SELECTOR_OPTIONS: dict[str, tuple[str, ...]] = {
    ORPHANS: (),
    SESSION_ORPHANS: ("preserve_important",),
    DUPLICATES: (),
    CLEANUP: ("remove_empty", "remove_orphaned_tags", "fix_metadata"),
    LEFTOVER_VECTORS: (),
}


def maintenance_selector(operation: str, **options: bool) -> dict:
    """The scope a proposal names: the operation and its options, the only shape the executor accepts."""
    return {"operation": operation, **{name: bool(options[name]) for name in SELECTOR_OPTIONS[operation]}}


async def _fingerprints(kb: Any, fact_ids: list[str]) -> dict[str, str]:
    """A digest per fact that still has a stored hash; a missing fact has none."""
    pairs = await read_in_batches(
        kb.redis_client, fact_ids, lambda pipe, fact_id: pipe.hmget(f"fact:{fact_id}", "content", "metadata")
    )
    return {i: content_digest(repr(pair)) for i, pair in zip(fact_ids, pairs) if any(v is not None for v in pair)}


async def _fact_entries(kb: Any, kind: str, fact_ids: list[str]) -> list[list[str]]:
    prints = await _fingerprints(kb, fact_ids)
    return [[kind, i, prints[i]] for i in fact_ids if i in prints]


async def find_session_orphans(kb: Any) -> tuple[int, int, list[dict]]:
    """Facts checked, facts that name a chat, and those whose chat is gone.

    The one judgement of "gone", for the report, the proposal and its execution alike (#21383).
    """
    manager = await judging_chat_manager()
    checked, with_session, tracked, _ = await asyncio.to_thread(scan_redis_for_session_orphans, kb.redis_client, set())
    gone = {sid for sid in {f["session_id"] for f in tracked} if await chat_is_gone(manager, sid)}
    return checked, with_session, [f for f in tracked if f["session_id"] in gone]


def split_important(orphans: list[dict], preserve_important: bool) -> tuple[list[str], list[dict]]:
    """The ids that may be proposed, and the facts kept because they are marked important."""
    kept = [f["fact_id"] for f in orphans if preserve_important and (f["important"] or f["preserve"])]
    chosen = [f["fact_id"] for f in orphans if f["fact_id"] not in set(kept)]
    return chosen, [{"fact_id": i, "reason": "marked as important/preserve"} for i in kept]


async def session_entries(kb: Any, orphans: list[dict], preserve_important: bool) -> tuple[list[list[str]], list[dict]]:
    """What a proposal for these session orphans lists, and what it leaves."""
    chosen, left = split_important(orphans, preserve_important)
    return await _fact_entries(kb, FACT, chosen), left


async def _orphans(kb: Any) -> tuple[list[list[str]], list[dict]]:
    _, orphaned, unchecked = await asyncio.to_thread(scan_redis_for_orphans, kb.redis_client)
    entries = await _fact_entries(kb, FACT, [f["fact_key"].removeprefix("fact:") for f in orphaned])
    return entries, [{"fact_id": f["fact_key"].removeprefix("fact:"), "reason": NOT_CHECKED} for f in unchecked]


async def _duplicates(kb: Any) -> list[list[str]]:
    fact_groups, _ = await scan_all_facts(kb)
    _, copies = await asyncio.to_thread(find_duplicates_in_groups, fact_groups)
    return await _fact_entries(kb, FACT, [key.removeprefix("fact:") for key in copies])


async def _cleanup(kb: Any, selector: dict) -> tuple[list[list[str]], list[dict]]:
    empty, malformed, tags, left = await kb.cleanup_candidates(
        remove_empty=selector["remove_empty"],
        remove_orphaned_tags=selector["remove_orphaned_tags"],
        fix_metadata=selector["fix_metadata"],
    )
    entries = await _fact_entries(kb, EMPTY_FACT, empty) + await _fact_entries(kb, MALFORMED, malformed)
    return entries + [[TAG, name, ""] for name in tags], left


async def find_candidates(kb: Any, selector: dict) -> tuple[list[list[str]], list[dict]]:
    """The entries *selector* covers now, and the facts it leaves alone, each with the reason."""
    operation = selector["operation"]
    if operation == SESSION_ORPHANS:
        _, _, orphans = await find_session_orphans(kb)
        return await session_entries(kb, orphans, selector["preserve_important"])
    if operation == ORPHANS:
        return await _orphans(kb)
    if operation == DUPLICATES:
        return await _duplicates(kb), []
    if operation == LEFTOVER_VECTORS:
        return (await leftover_census(kb)).leftovers, []
    return await _cleanup(kb, selector)


def judge_maintenance_entries(
    current: list[list[str]], approved: list[list[str]]
) -> tuple[list[list[str]], list[dict]]:
    """Split the approved entries into those still as proposed and those to leave, with the reason."""
    now = {(kind, ident): fingerprint for kind, ident, fingerprint in current}
    eligible, skipped = [], []
    for kind, ident, fingerprint in approved:
        if now.get((kind, ident)) == fingerprint:
            eligible.append([kind, ident, fingerprint])
            continue
        reason = "changed since the proposal" if (kind, ident) in now else "no longer a candidate"
        skipped.append({"kind": kind, "id": ident, "reason": reason})
    return eligible, skipped
