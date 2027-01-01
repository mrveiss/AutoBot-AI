# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge-change event: what changed, told only to those who may read it (#23560).

The fact store, the fact relations and the memory graph note each committed write here. Notes are gathered for
``COALESCE_SECONDS``, so a bulk import is one event and not one per fact, and published on the
live-event bus as ``knowledge_changed`` on ``knowledge:changes``. An event carries ids and the
kind of change, never a text: the reader reads the change through the normal routes.

Every signed-in socket may subscribe. What it is sent is decided for each socket as the event is
delivered (:func:`for_subscriber`): a fact by ``knowledge.search_filters.can_read_fact``, the one
read rule, a relation between facts by that rule for both of them, and a memory-graph change to
administrators, the only readers of the memory routes.

A note never raises and never waits: what has to be read for it (the two facts of a relation) is read
at publish time, a publish that fails is logged, and the write stands. Notes not yet published are lost when
the process stops; readers read again when they reconnect.
"""

from __future__ import annotations

import asyncio
import json
from functools import lru_cache
from typing import Any, Dict, Iterable, Optional, Tuple

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The one ``knowledge:`` channel.
KNOWLEDGE_CHANGES_CHANNEL = "knowledge:changes"
#: The registered live-event type (docs/developer/EVENT_STATE_DOCTRINE.md).
KNOWLEDGE_CHANGED = "knowledge_changed"
ADDED, UPDATED, REMOVED = "added", "updated", "removed"

COALESCE_SECONDS = env_float_clamped("AUTOBOT_KB_CHANGE_COALESCE_SECONDS", 2.0, 0.0, 60.0)
#: Ids listed per audience in one event; past it the event says there is ``more``.
MAX_LISTED_CHANGES = 200

#: The metadata the read rule decides on; nothing else of a fact is kept or sent on.
_OWNERSHIP_FIELDS = ("owner_id", "visibility", "access_level", "shared_with", "group_ids", "organization_id")

#: Noted and not yet published, by (kind, id). Lost with the process; the graph's own routes stay the truth.
_pending: Dict[Tuple[str, str], Dict[str, Any]] = {}
_flush_task: Optional[asyncio.Task] = None


def _scope(*required: Dict[str, Any]) -> str:
    """One way to be a reader of a change: every one of *required* has to be readable."""
    kept = [{k: m[k] for k in (*_OWNERSHIP_FIELDS, "admins_only") if k in m} for m in required]
    return json.dumps(kept, sort_keys=True, default=str)


def note_fact_change(
    fact_id: str, change: str, before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]
) -> None:
    """Note a committed fact write. Who could read it *before* and who can *after* are both told."""
    versions = [metadata for metadata in (before, after) if metadata is not None]
    _note("fact", fact_id, change, lambda: {_scope(metadata) for metadata in versions})


def note_fact_relation_change(source_id: str, relation_type: str, target_id: str, change: str) -> None:
    """Note a committed relation between two facts, for those who may read both. Never raises."""
    entry = _note("relation", f"{source_id}|{relation_type}|{target_id}", change, set)
    if entry is not None:
        entry["ends"] = (source_id, target_id)  # who may read it is looked up at publish time


def note_graph_change(kind: str, ident: str, change: str) -> None:
    """Note a committed memory-graph write; *kind* is ``entity`` or ``relation``."""
    _note(kind, ident, change, lambda: {_scope({"admins_only": True})})


def _merged(earlier: str, later: str) -> str:
    """One change for two of the same thing within a window."""
    if later == REMOVED:
        return REMOVED
    if earlier == ADDED:
        return ADDED
    return UPDATED


def _note(kind: str, ident: str, change: str, scopes: Any) -> Optional[Dict[str, Any]]:
    global _flush_task
    try:
        entry = _pending.get((kind, ident))
        if entry is None:
            entry = _pending[(kind, ident)] = {"change": change, "scopes": scopes()}
        else:
            entry["change"] = _merged(entry["change"], change)
            entry["scopes"] |= scopes()
        loop = asyncio.get_running_loop()
        if _flush_task is None or _flush_task.done() or _flush_task.get_loop() is not loop:
            _flush_task = fire_and_forget(_flush_after_window(), name="knowledge-change-flush")
        return entry
    except Exception as exc:  # the write is committed: telling about it must not fail it
        logger.warning("Could not note a knowledge change (%s %s): %s", kind, change, type(exc).__name__)
        return None


async def _flush_after_window() -> None:
    while _pending:  # a note made during a publish goes out with the next window
        await asyncio.sleep(COALESCE_SECONDS)
        await flush()


def _groups(taken: Dict[Tuple[str, str], Dict[str, Any]]) -> list:
    """The changes gathered by audience, each audience once with its first ``MAX_LISTED_CHANGES`` ids."""
    grouped: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    for (kind, ident), entry in taken.items():
        key = tuple(sorted(entry["scopes"]))
        group = grouped.setdefault(key, {"scopes": [json.loads(s) for s in key], "changes": [], "more": False})
        if len(group["changes"]) < MAX_LISTED_CHANGES:
            group["changes"].append({"kind": kind, "id": ident, "change": entry["change"]})
        else:
            group["more"] = True
    return list(grouped.values())


async def _scope_of_ends(ends: Tuple[str, str]) -> str:
    """The scope of a relation between facts; an end that cannot be read leaves it to administrators."""
    try:
        from knowledge import fact_store  # lazy: fact_store imports this module

        rows = [await fact_store.load_fact(fact_id) for fact_id in ends]
        return _scope(*[(row or {}).get("metadata") or {} for row in rows])  # no row: no owner
    except Exception as exc:
        logger.warning("Could not look up who may read a relation: %s", type(exc).__name__)
        return _scope({"admins_only": True})


async def flush() -> None:
    """Publish what has been noted, as one event. Never raises."""
    if not _pending:
        return
    taken = dict(_pending)
    _pending.clear()
    try:
        for entry in taken.values():
            if "ends" in entry:
                entry["scopes"] = {await _scope_of_ends(entry["ends"])}
        from events.bus import publish_event  # lazy: the fact store must not load the bus to be imported

        await publish_event(KNOWLEDGE_CHANGES_CHANNEL, KNOWLEDGE_CHANGED, {"groups": _groups(taken)})
    except Exception as exc:
        logger.warning("Could not publish %d knowledge change(s): %s", len(taken), type(exc).__name__)


@lru_cache(maxsize=1)
def _read_rule() -> Any:
    """The rule object only: ``check_access`` decides on the record it is given, so it needs no Redis."""
    from knowledge.ownership import KnowledgeOwnership

    return KnowledgeOwnership(None)


async def _may_read_all(principal: Dict[str, Any], required: list, context: tuple) -> bool:
    from knowledge.search_filters import can_read_fact

    for metadata in required:
        if metadata.get("admins_only"):
            if not is_admin_role(principal.get("role")):
                return False
        elif not await can_read_fact(_read_rule(), "", metadata, principal, context=context):
            return False
    return True


async def _may_read(principal: Dict[str, Any], scopes: Iterable[list], context: tuple) -> bool:
    for required in scopes:
        if await _may_read_all(principal, required, context):
            return True
    return False


async def for_subscriber(ws: Any, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """*message* as the socket's signed-in user may have it, or ``None``; no principal or an error is ``None``.

    The audiences are removed, and so is the event number: a gap in the numbers would count the
    changes this reader was not told about.
    """
    try:
        from knowledge.search_filters import request_user_context  # lazy: the fact store imports this module

        principal = getattr(ws.state, "live_principal", None)
        if not principal:
            return None
        context = await request_user_context(principal)
        changes, more = [], False
        for group in message["payload"]["groups"]:
            if await _may_read(principal, group["scopes"], context):
                changes.extend(group["changes"])
                more = more or group["more"]
        if not changes:
            return None
        kept = {key: message[key] for key in ("type", "channel", "event_type")}
        return {**kept, "payload": {"changes": changes, "more": more}}
    except Exception as exc:
        logger.warning("Withheld a knowledge change, the reader could not be checked: %s", type(exc).__name__)
        return None
