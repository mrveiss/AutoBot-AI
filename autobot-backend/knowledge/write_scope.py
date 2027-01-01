# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who a knowledge-base write is for -- the guard on caller-supplied ownership (#19517).

Any metadata an agent, an MCP client or a task payload hands to a KB write is the caller's
text: ``visibility: system`` made a fact readable by every signed-in user, ``owner_id``
filed it under someone else. :func:`guard_caller_metadata` is the one rule, applied in
``KnowledgeBase.store_fact`` / ``update_fact`` (every ``add_document`` / ``add_file`` /
``add_content`` write ends in ``store_fact``).

A write is a *caller* write only when the code that took it from a caller entered a
:func:`caller_write_scope`. That scope is a ``ContextVar`` set by Python code at the
boundary -- never read out of the metadata, so a caller's claim to be internal (an
``ingest_route`` or ``source_type`` of its choosing) changes nothing. A write made with
no scope keeps the ownership its own code set; system-internal ingest (sync, connectors, diaries,
imports) enters :func:`internal_write_scope` to say so. A write that names ownership with neither scope
is logged, which is how the sites still to move are found before the chokepoint closes (#20183).

Inside a scope an admin sets ownership as asked; anyone else's ownership fields are
dropped (:func:`knowledge.ownership_index.drop_ownership_unless_admin`) and their own
id and organisation are stamped from the verified principal. A non-admin scope with no
principal id refuses the write: an ownerless fact is not private, it is up for
reclassification (``knowledge.ingestion_visibility``).

In every scope and in none, admins included, a write also loses the provenance that exempts a fact from
age-based retention, unless its code entered :func:`retention_exempt_writes` (#22348).
"""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, Optional

from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.principal import resolve_principal_id
from knowledge.identical_passages import ALSO_IN
from knowledge.ownership_index import OWNERSHIP_KEYS, drop_ownership_unless_admin
from knowledge.provenance import CLAUDE_MEMORY_CATEGORY, reserved_provenance_keys
from llm_shared.run_credentials import get_llm_principal

logger = get_logger(__name__)


#: Scope fields a caller never sets through a scoped write, beyond ``OWNERSHIP_KEYS``: ``board_id`` files a
#: fact under a project board's members, and nothing that takes a caller's metadata sets it (#19517).
_CALLER_SCOPE_KEYS = ("board_id",)


#: The answer to an update that moves a fact into the Claude-memory category (#22348).
RESERVED_CATEGORY = "This category is reserved for imported Claude memory"


class KbWriteDenied(PermissionError):
    """A caller-controlled write with no verified principal to own it."""


@dataclass(frozen=True)
class CallerWrite:
    """The verified principal a caller-controlled write is made for."""

    user_id: Optional[str] = None
    org_id: Optional[str] = None
    role: Optional[str] = None


_CALLER_WRITE: ContextVar[Optional[CallerWrite]] = ContextVar("kb_caller_write", default=None)
_INTERNAL_WRITE: ContextVar[bool] = ContextVar("kb_internal_write", default=False)
_SERVER_SOURCE_TYPE: ContextVar[Optional[str]] = ContextVar("kb_server_source_type", default=None)
_RETENTION_EXEMPT_WRITE: ContextVar[bool] = ContextVar("kb_retention_exempt_write", default=False)
_OWNERSHIP_FIELDS = OWNERSHIP_KEYS + ("owner_id", "user_id")


@contextmanager
def internal_write_scope() -> Iterator[None]:
    """Mark the KB writes in this ``with`` block as system-internal: their own code sets the ownership (#20183).

    The named counterpart of :func:`caller_write_scope`. A ``ContextVar`` set by Python code at the site,
    never read out of metadata. Code that takes metadata from a caller must not enter it.
    """
    token = _INTERNAL_WRITE.set(True)
    try:
        yield
    finally:
        _INTERNAL_WRITE.reset(token)


@contextmanager
def server_source_type(source_type: str) -> Iterator[None]:
    """The ``source_type`` server code gives the new facts stored in this block, in any caller's scope (#18122).

    A ``ContextVar`` like the scopes, so a caller's metadata cannot choose it: a non-admin's own
    ``source_type`` is still dropped. Enter it only with a constant of the writing code.
    """
    token = _SERVER_SOURCE_TYPE.set(source_type)
    try:
        yield
    finally:
        _SERVER_SOURCE_TYPE.reset(token)


@contextmanager
def retention_exempt_writes() -> Iterator[None]:
    """Let the KB writes in this block say that a connector or the Claude-memory importer made them (#22348).

    Age-based retention keeps such facts for ever, so this is entered only by those two writers and by the restore
    of a server-made backup, never by code that takes the metadata from a client. It is separate from
    :func:`internal_write_scope` because some internal writers (the watch folder) store a category a person chose.
    """
    token = _RETENTION_EXEMPT_WRITE.set(True)
    try:
        yield
    finally:
        _RETENTION_EXEMPT_WRITE.reset(token)


#: The KB layer's own modules: the write site is the first frame outside them.
_KB_LAYER_MODULES = frozenset(
    {
        "knowledge.write_scope",
        "knowledge.facts",
        "knowledge.fact_aggregate",  # the ``invalidates_fact_rows`` wrapper around ``store_fact``/``update_fact``
        "knowledge.documents",
        "knowledge.document_ingest",
        "knowledge.kb_ingest_result",
    }
)


def _write_site() -> tuple:
    """(module, function) of the code that made the write: the first frame outside the KB layer."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get("__name__") in _KB_LAYER_MODULES:
        frame = frame.f_back
    if frame is None:
        return ("<unknown>", "<unknown>")
    return (frame.f_globals.get("__name__", "<unknown>"), frame.f_code.co_name)


def _note_unscoped_ownership(metadata: Optional[Dict[str, Any]]) -> None:
    """Log, once per call site, a write that names ownership with no scope: the sites still to enter one (#20183)."""
    named = sorted(k for k in _OWNERSHIP_FIELDS if k in (metadata or {}))
    if not named or _INTERNAL_WRITE.get():
        return
    site = _write_site()
    log_once(
        logger,
        logging.INFO,
        "unscoped-write:%s.%s" % site,
        "Unscoped KB write at %s.%s names ownership %s: enter internal_write_scope or caller_write_scope",
        site[0],
        site[1],
        named,
    )


@contextmanager
def caller_write_scope(user_id: Any = None, org_id: Any = None, role: Any = None) -> Iterator[CallerWrite]:
    """Mark the KB writes in this ``with`` block as made on behalf of a caller; reset on exit."""
    principal = CallerWrite(str(user_id) if user_id else None, str(org_id) if org_id else None, role)
    token = _CALLER_WRITE.set(principal)
    try:
        yield principal
    finally:
        _CALLER_WRITE.reset(token)


def caller_write_scope_for(user: Optional[Dict[str, Any]]) -> Any:
    """:func:`caller_write_scope` for an authenticated user dict: its id, organisation and role."""
    user = user or {}
    return caller_write_scope(resolve_principal_id(user), user.get("org_id"), user.get("role"))


async def add_document_as(
    kb: Any,
    user: Optional[Dict[str, Any]],
    *,
    content: str,
    metadata: Optional[Dict[str, Any]] = None,
    source: Any = None,
) -> Any:
    """``kb.add_document`` as the authenticated *user*: their ownership, never the payload's.

    ``add_document`` takes no ``source``; it is folded into the metadata after the guard (it names
    no owner), so the route's ``source`` still reaches the stored fact.
    """
    with caller_write_scope_for(user):
        guarded = dict(guard_caller_metadata(metadata) or {})
        if source:
            guarded["source"] = source
        return await kb.add_document(content=content, metadata=guarded)


def agent_write_scope() -> Any:
    """:func:`caller_write_scope` for an agent's tool call: the turn's signed-in user, never an admin."""
    user_id, org_id = get_llm_principal() or (None, None)
    return caller_write_scope(user_id, org_id)


def current_caller_write() -> Optional[CallerWrite]:
    """The principal of the enclosing :func:`caller_write_scope`, or None for a system-internal write."""
    return _CALLER_WRITE.get()


def _drop_reserved_provenance(metadata: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """*metadata* without the keys that exempt a fact from retention, unless in :func:`retention_exempt_writes`."""
    reserved = () if _RETENTION_EXEMPT_WRITE.get() else reserved_provenance_keys(metadata)
    if not reserved:
        return metadata
    logger.info("Dropped %s from a KB write: only a connector or the Claude-memory importer sets it", reserved)
    return {key: value for key, value in metadata.items() if key not in reserved}


def reserved_category_error(update: Optional[Dict[str, Any]], stored: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The refusal of an *update* that would move a fact into the Claude-memory category, else None (#22348).

    A category is what a person chose, so dropping it and reporting success would mislead. A fact *stored* there may
    be edited: its page sends the category back unchanged.
    """
    moved = (update or {}).get("category") == CLAUDE_MEMORY_CATEGORY != stored.get("category")
    return {"status": "error", "message": RESERVED_CATEGORY} if moved and not _RETENTION_EXEMPT_WRITE.get() else None


def guard_caller_metadata(metadata: Optional[Dict[str, Any]], *, stamp: bool = True) -> Optional[Dict[str, Any]]:
    """*metadata* as the enclosing code may write it: ownership per scope, retention-exempt provenance dropped.

    ``stamp=False`` is for an update, which edits fields and must not re-own the fact.
    """
    guarded = _drop_reserved_provenance(_guard_ownership(metadata, stamp))
    if guarded and ALSO_IN in guarded:  # a search answer works it out per reader; never stored (#24060)
        guarded = {key: value for key, value in guarded.items() if key != ALSO_IN}
    return guarded


def _guard_ownership(metadata: Optional[Dict[str, Any]], stamp: bool) -> Optional[Dict[str, Any]]:
    """*metadata* with the ownership the enclosing :func:`caller_write_scope` allows; unchanged outside one."""
    caller = _CALLER_WRITE.get()
    if caller is None:
        if stamp:
            _note_unscoped_ownership(metadata)
        return metadata
    if is_admin_role(caller.role):
        return metadata
    if stamp and not caller.user_id:
        logger.warning("Refused a KB write from a caller scope with no verified principal")
        raise KbWriteDenied("A knowledge-base write needs a verified principal to own it")
    guarded = {
        k: v for k, v in drop_ownership_unless_admin(metadata, caller.role).items() if k not in _CALLER_SCOPE_KEYS
    }
    if stamp:
        guarded["owner_id"] = caller.user_id
        if caller.org_id:
            guarded["organization_id"] = caller.org_id
        if source_type := _SERVER_SOURCE_TYPE.get():
            guarded["source_type"] = source_type
    return guarded
