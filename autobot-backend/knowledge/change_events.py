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
#: How many changes may wait for one event, so a loop that ends inside the window cannot pile them up.
MAX_PENDING_CHANGES = 5 * MAX_LISTED_CHANGES

#: The metadata the read rule decides on; nothing else of a fact is kept or sent on.
_OWNERSHIP_FIELDS = ("owner_id", "visibility", "access_level", "shared_with", "group_ids", "organization_id")

#: Noted and not yet published, by (kind, id). Lost with the process; the graph's own routes stay the truth.
_pending: Dict[Tuple[str, str], Dict[str, Any]] = {}
_flush_timer: Optional[asyncio.TimerHandle] = None  # runs while a window is open; a task exists only to publish
_timer_loop: Optional[asyncio.AbstractEventLoop] = None
_flush_task: Optional[asyncio.Task] = None
_unlisted = False  # something changed that no ids are listed for


def _scope(*required: Dict[str, Any]) -> str:
    """One way to be a reader of a change: every one of *required* has to be readable."""
    kept = [{k: m[k] for k in (*_OWNERSHIP_FIELDS, "admins_only") if k in m} for m in required]
    return json.dumps(kept, sort_keys=True, default=str)


def note_fact_change(
    fact_id: str, change: str, before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]
) -> None:
    """Note a committed fact write. Who could read it *before* and who can *after* are both told.

    A research-quarantined version is nobody's to read (the normal read hides it from everyone), so a fact that
    is quarantined both before and after is not told about at all.
    """
    versions = [metadata for metadata in (before, after) if metadata is not None and not _quarantined(metadata)]
    if not versions:
        return
    _note("fact", fact_id, change, lambda: {_scope(metadata) for metadata in versions})


def _quarantined(metadata: Any) -> bool:
    from knowledge.quarantine import is_quarantined  # lazy: the fact store imports this module

    return is_quarantined({"metadata": metadata})


def note_unlisted_change() -> None:
    """Note a change no ids are listed for: every open view reads the knowledge again. Never raises."""
    global _unlisted
    _unlisted = True
    try:
        _ensure_flush()
    except RuntimeError as exc:  # no running loop: the next note's flush carries it
        logger.warning("Could not schedule the knowledge change event: %s", type(exc).__name__)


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


def _ensure_flush() -> None:
    """Have a window open on the running loop: what is noted is published when it ends."""
    global _flush_timer, _timer_loop
    loop = asyncio.get_running_loop()
    if _flush_timer is None or _timer_loop is not loop:
        _flush_timer, _timer_loop = loop.call_later(COALESCE_SECONDS, _window_ended), loop


def _window_ended() -> None:
    """Publish what is noted, one publish at a time: one still under way opens the next window at its end."""
    global _flush_timer, _flush_task
    _flush_timer = None
    running = _flush_task is not None and not _flush_task.done()
    if not running or _flush_task.get_loop() is not asyncio.get_running_loop():
        _flush_task = fire_and_forget(_publish_noted(), name="knowledge-change-flush")


async def stop_change_events() -> None:
    """End the window and a publish under way, and publish what is still noted, for app shutdown. Never raises."""
    global _flush_timer, _flush_task
    timer, _flush_timer = _flush_timer, None
    if timer is not None:
        timer.cancel()
    task, _flush_task = _flush_task, None
    if task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop():
        task.cancel()
        await asyncio.wait({task})
    await flush()


def _note(kind: str, ident: str, change: str, scopes: Any) -> Optional[Dict[str, Any]]:
    try:
        entry = _pending.get((kind, ident))
        if entry is None and len(_pending) >= MAX_PENDING_CHANGES:
            note_unlisted_change()
            return None
        if entry is None:
            entry = _pending[(kind, ident)] = {"change": change, "scopes": scopes()}
        else:
            entry["change"] = _merged(entry["change"], change)
            entry["scopes"] |= scopes()
        _ensure_flush()
        return entry
    except Exception as exc:  # the write is committed: telling about it must not fail it
        logger.warning("Could not note a knowledge change (%s %s): %s", kind, change, type(exc).__name__)
        return None


def _groups(taken: Dict[Tuple[str, str], Dict[str, Any]]) -> list:
    """The changes gathered by audience, each audience once with its first ``MAX_LISTED_CHANGES`` ids."""
    grouped: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    for (kind, ident), entry in taken.items():
        if not entry["scopes"]:  # nobody may be told
            continue
        key = tuple(sorted(entry["scopes"]))
        group = grouped.setdefault(key, {"scopes": [json.loads(s) for s in key], "changes": [], "more": False})
        if len(group["changes"]) < MAX_LISTED_CHANGES:
            group["changes"].append({"kind": kind, "id": ident, "change": entry["change"]})
        else:
            group["more"] = True
    return list(grouped.values())


async def _scopes_of_ends(ends: Tuple[str, str]) -> set:
    """Who may be told of a relation between facts: nobody when an end is quarantined.

    An end that cannot be read leaves it to administrators.
    """
    try:
        from knowledge import fact_store  # lazy: fact_store imports this module

        rows = [await fact_store.load_fact(fact_id) for fact_id in ends]
        found = [(row or {}).get("metadata") or {} for row in rows]  # no row: no owner
        return set() if any(map(_quarantined, found)) else {_scope(*found)}
    except Exception as exc:
        logger.warning("Could not look up who may read a relation: %s", type(exc).__name__)
        return {_scope({"admins_only": True})}


def _put_back(taken: Dict[Tuple[str, str], Dict[str, Any]]) -> None:
    """Return unpublished entries to the waiting ones; one noted again meanwhile is merged as ``_note`` does."""
    for key, entry in taken.items():
        newer = _pending.get(key)
        if newer is not None:
            entry["change"] = _merged(entry["change"], newer["change"])
            entry["scopes"] |= newer["scopes"]
        _pending[key] = entry


async def _publish_noted() -> None:
    await flush()
    if _pending or _unlisted:  # noted during the publish
        _ensure_flush()


async def flush() -> None:
    """Publish what has been noted, as one event. Never raises."""
    global _unlisted
    if not _pending and not _unlisted:
        return
    taken, unlisted = dict(_pending), _unlisted
    _pending.clear()
    _unlisted = False
    try:
        for entry in taken.values():
            if "ends" in entry:
                entry["scopes"] = await _scopes_of_ends(entry["ends"])
        await _publish(taken, unlisted)
    except asyncio.CancelledError:  # shutdown ends the task mid-way: what it took is still to be told
        _put_back(taken)
        _unlisted = _unlisted or unlisted
        raise
    except Exception as exc:
        logger.warning("Could not publish %d knowledge change(s): %s", len(taken), type(exc).__name__)


async def _publish(taken: Dict[Tuple[str, str], Dict[str, Any]], unlisted: bool) -> None:
    from events.bus import publish_event  # lazy: the fact store must not load the bus to be imported

    groups = _groups(taken)
    if unlisted:  # one way to be a reader that requires nothing: every signed-in user is told to read again
        groups.append({"scopes": [[]], "changes": [], "more": True})
    if groups:
        await publish_event(KNOWLEDGE_CHANGES_CHANNEL, KNOWLEDGE_CHANGED, {"groups": groups})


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


async def _role_now(principal: Dict[str, Any]) -> str:
    """The role of the account, read again, when the socket was opened as an administrator's.

    A socket's role is from its sign-in, so an administrator's is confirmed at each event; an account that
    may no longer sign in or cannot be read is not an administrator here. With authentication off there are no
    accounts to read.
    """
    role = principal.get("role")
    if not is_admin_role(role):
        return role
    from auth_middleware import get_auth_middleware  # lazy: the fact store imports this module
    from services.mcp_admin_access import current_role_of

    if not get_auth_middleware().enable_auth:
        return role
    user_id = principal.get("user_id")
    return (await current_role_of(str(user_id)) if user_id else None) or ""


async def _reader(principal: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], tuple]]:
    """The reader as of now and their (user, org, teams); ``None`` when the teams could not be looked up."""
    from knowledge import tenant_groups
    from knowledge.search_filters import extract_user_context_from_request

    user_id, org_id, group_ids = extract_user_context_from_request(principal)
    teams = group_ids or await tenant_groups.team_ids_of(user_id, org_id)
    if teams is None:
        return None
    return {**principal, "role": await _role_now(principal)}, (user_id, org_id, teams)


async def for_subscriber(ws: Any, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """*message* as the socket's signed-in user may have it, or ``None``; no principal or an error is ``None``.

    The reader is looked up once per event, bounded by the send timeout: the caller runs this outside its own,
    so a slow store costs the reader this event and not the socket. The audiences are removed, and so is the
    event number: a gap in the numbers would count the changes this reader was not told about.
    """
    try:
        from events.client_sender import CLIENT_SEND_TIMEOUT_S  # lazy: the events package loads the bus

        principal = getattr(ws.state, "live_principal", None)
        if not principal:
            return None
        reader = await asyncio.wait_for(_reader(principal), CLIENT_SEND_TIMEOUT_S)
        if reader is None:
            return None
        changes, more = [], False
        for group in message["payload"]["groups"]:
            if await _may_read(reader[0], group["scopes"], reader[1]):
                changes.extend(group["changes"])
                more = more or group["more"]
        if not changes and not more:
            return None
        kept = {key: message[key] for key in ("type", "channel", "event_type")}
        return {**kept, "payload": {"changes": changes, "more": more}}
    except Exception as exc:
        logger.warning("Withheld a knowledge change, the reader could not be checked: %s", type(exc).__name__)
        return None
