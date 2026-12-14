# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sync removals beyond a changed file's own chunks are PROPOSED, never applied (#20028, #17038).

Owner decision 2026-11-28 on #20028: the incremental sync deletes automatically only what it replaces
itself -- a changed file's own old chunks, created and tracked by the sync, verified unmodified, one audit
row per deletion (``knowledge_sync_replacement``, decision 2026-10-30). Every other removal is a proposal in
the approval queue, and a human's approval is what deletes:

* ``partial_tree``: tracked files missing while their directory remains;
* ``expired``: facts past their TTL. The file is re-indexed first, so a stale fact is refreshed, and the
  superseded facts are what is proposed;
* ``directory_missing``: tracked files whose whole directory is gone (a deliberate delete, or an unmounted
  tree: the sync cannot tell, so a person decides, #19701).

One open proposal per kind per project root (dedupe key ``scope``), so a repeated sync never stacks copies.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List

from fastapi import HTTPException
from sqlalchemy import Select, select

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from knowledge.serving import STORE_CHROMA, clear_superseded, is_superseded, mark_superseded
from knowledge_sync_replacement import SYNC_AUDIT_ACTOR, SYNC_SERVICE_USER, _is_protected, record_fact_removal
from models.approval import Approval, ApprovalStatus, ApprovalType
from services.approval_execution import register_post_approval_action, verified_decider
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import (
    cleanup_proposal,
    create_proposal_once,
    record_cleanup_outcome,
    record_cleanup_proposed,
    require_context,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route to the executor below.
ACTION = "kb_sync_removal"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "knowledge_sync_removal_proposals"
#: The dedupe key in the approval context: ``<kind>:<root digest>``.
SCOPE_KEY = "scope"

PARTIAL_TREE = "partial_tree"
EXPIRED = "expired"
DIRECTORY_MISSING = "directory_missing"
_REASONS = {
    PARTIAL_TREE: "their source files are missing while the directory they were in remains",
    EXPIRED: "they passed their time-to-live and the source was re-indexed, so a newer copy exists",
    DIRECTORY_MISSING: "the directory of their source files is gone (deleted, or a tree that is not mounted)",
}
_SERVICE_USER = SYNC_SERVICE_USER
#: Where the sync keeps its tracked-file state, relative to the project root (see ``IncrementalKnowledgeSync``).
_STATE_FILE = ("data", "file_metadata.json")
_SAMPLE = 10
#: ``_remove_one``'s outcome for a fact the sync already replaced: the removal's post-condition holds.
_GONE = "already gone"


def _digest(text: str) -> str:
    return content_digest(text, width=16)


def _scope(kind: str, project_root: Any, fact_ids: Iterable[str]) -> str:
    """``<kind>:<root>:<batch>``: one open proposal per exact batch, so a new batch is never dropped (#20028)."""
    return f"{kind}:{_digest(str(project_root))}:{_digest(chr(10).join(sorted(set(fact_ids))))}"


async def live_fact_ids(kb: Any, fact_ids: Iterable[str]) -> List[str]:
    """The ids that still name a stored fact; a gone fact has nothing left to remove."""
    ids = list(dict.fromkeys(fact_ids))
    found = await asyncio.gather(*[asyncio.to_thread(kb.get_fact, fid) for fid in ids], return_exceptions=True)
    return [fid for fid, fact in zip(ids, found) if fact and not isinstance(fact, Exception)]


def _text(kind: str, entries: Dict[str, List[str]]) -> tuple[str, str]:
    total = sum(len(ids) for ids in entries.values())
    sample = "\n".join(f"- {path} ({len(ids)})" for path, ids in list(entries.items())[:_SAMPLE])
    more = len(entries) - _SAMPLE
    tail = f"\n- ... and {more} more source file(s)" if more > 0 else ""
    title = f"Remove {total} knowledge fact(s) from {len(entries)} synced source file(s)"
    return title, f"Proposed because {_REASONS[kind]}. Approving deletes exactly these facts:\n{sample}{tail}"


async def _create(
    service: ApprovalGateService,
    kind: str,
    scope: str,
    root: str,
    entries: Dict[str, List[str]],
    approval_id: uuid.UUID,
) -> Approval:
    """The durable audit row first (no row, no proposal), then the pending approval it names."""
    await record_cleanup_proposed(
        approval_id, _SERVICE_USER, operation="knowledge.sync_removal_proposed", resource=f"kb-sync:{scope}"
    )
    title, description = _text(kind, entries)
    context = {
        "action": ACTION,
        "kind": kind,
        SCOPE_KEY: scope,
        "project_root": root,
        "sources": entries,
        "fact_ids": [fid for ids in entries.values() for fid in ids],
    }
    return await service.create_approval(
        **cleanup_proposal(
            _SERVICE_USER, title=title, description=description, context=context, approval_id=approval_id
        )
    )


async def _propose_in_session(
    session: "AsyncSession", kind: str, root: str, entries: Dict[str, List[str]], scope: str
) -> None:
    service = ApprovalGateService(session)
    await create_proposal_once(
        service,
        ACTION,
        SCOPE_KEY,
        scope,
        lambda approval_id: _create(service, kind, scope, root, entries, approval_id),
        current_user=_SERVICE_USER,
        resource=f"kb-sync:{scope}",
    )


async def _set_mark(kb: Any, fact_id: str, marking: bool) -> None:
    """Withhold (*marking*) or serve again one fact; protected, gone and already-in-state facts are left alone."""
    fact = await asyncio.to_thread(kb.get_fact, fact_id)
    metadata = (fact or {}).get("metadata") or {}
    if not fact or is_superseded(metadata) == marking or (marking and _is_protected(metadata)):
        return
    fragment = (mark_superseded if marking else clear_superseded)(STORE_CHROMA)
    result = await kb.update_fact(fact_id, metadata=fragment, touch=False)  # merged; no user-edit stamp
    if isinstance(result, dict) and result.get("status") == "error":
        logger.warning("KB sync removal: fact %s could not be %s", fact_id, "withheld" if marking else "released")


async def _set_marks(fact_ids: Iterable[str], marking: bool) -> None:
    """Withhold from search (#22384) or release the facts of a removal proposal; never raises."""
    from knowledge_base import get_knowledge_base  # lazy, as in execute_sync_removal: pulls in the knowledge stack

    try:
        kb = await get_knowledge_base()
        for fact_id in dict.fromkeys(fact_ids):
            await _set_mark(kb, fact_id, marking)
    except Exception:
        logger.exception("KB sync removal: could not %s its facts", "withhold" if marking else "release")


def _other_pending_stmt(excluding: uuid.UUID) -> Select:
    """The contexts of every pending removal proposal except *excluding* (the filter ``find_pending_proposal`` uses)."""
    return (
        select(Approval.context)
        .where(
            Approval.company_id.is_(None),
            Approval.status == ApprovalStatus.PENDING.value,
            Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value,
            Approval.context["action"].astext == ACTION,
            Approval.id != excluding,
        )
        .order_by(Approval.id)
    )


async def _held_by_other_proposals(session: "AsyncSession", excluding: uuid.UUID) -> set[str]:
    """The fact ids of every OTHER pending removal proposal: those facts must stay withheld (#22384)."""
    contexts = (await session.execute(_other_pending_stmt(excluding))).scalars().all()
    return {fid for context in contexts for fid in (context or {}).get("fact_ids", [])}


async def _release_unheld(approval: Approval, session: "AsyncSession", fact_ids: Iterable[str]) -> None:
    """Serve *fact_ids* again, except those another pending proposal still holds; on doubt they stay withheld."""
    try:
        held = await _held_by_other_proposals(session, approval.id)
    except Exception:
        logger.exception("KB sync removal: could not list the other pending proposals, facts stay withheld")
        return
    await _set_marks([fid for fid in fact_ids if fid not in held], False)


async def release_declined_removal(approval: Approval, session: "AsyncSession") -> None:
    """A rejected, expired or withdrawn proposal serves its facts again (#22384)."""
    await _release_unheld(approval, session, (approval.context or {}).get("fact_ids") or [])


async def propose_removal(kind: str, project_root: Any, entries: Dict[str, List[str]]) -> bool:
    """Propose removing *entries* (source path -> fact ids); True when a proposal is open for them.

    Never raises: a sync whose proposal could not be recorded has removed nothing, and the next run proposes
    again.
    """
    if not entries:
        return False
    from user_management.database import get_async_session_factory

    try:
        async with get_async_session_factory()() as session:
            ids = [fid for batch in entries.values() for fid in batch]
            await _propose_in_session(session, kind, str(project_root), entries, _scope(kind, project_root, ids))
        await _set_marks(ids, True)  # only once a proposal is open; a re-run of the same batch re-marks
        return True
    except HTTPException as exc:
        logger.error("KB sync removal (%s) was not proposed: %s", kind, exc.detail)
    except Exception:
        logger.exception("KB sync removal (%s) was not proposed", kind)
    return False


async def propose_for_paths(
    kind: str, kb: Any, project_root: Any, file_metadata: Dict[str, Any], paths: List[str]
) -> int:
    """Propose removing the facts of tracked *paths*; returns how many facts were proposed.

    A fact another file still relies on stays (#20074). A path with no stored fact left is dropped from
    *file_metadata*: that is only the sync's own record, not a stored fact.
    """
    entries: Dict[str, List[str]] = {}
    for path in paths:
        meta = file_metadata.get(path)
        if meta is None:
            continue
        others = {f for p, m in file_metadata.items() if p != path for f in (*m.fact_ids, *m.shared_fact_ids)}
        live = await live_fact_ids(kb, [f for f in (*meta.fact_ids, *meta.shared_fact_ids) if f not in others])
        if live:
            entries[meta.relative_path] = live
        else:
            del file_metadata[path]
    if entries and await propose_removal(kind, project_root, entries):
        return sum(len(ids) for ids in entries.values())
    return 0


async def propose_replaced(kind: str, kb: Any, project_root: Any, prior: Dict[str, Any], replaced: List[str]) -> int:
    """Propose removing *replaced* ids, grouped under the *prior* metadata of the files that held them."""
    live = set(await live_fact_ids(kb, replaced))
    entries = {}
    for meta in prior.values():
        ids = [f for f in dict.fromkeys((*meta.fact_ids, *meta.shared_fact_ids)) if f in live]
        if ids:
            entries[meta.relative_path] = ids
    if entries and await propose_removal(kind, project_root, entries):
        return len(live)
    return 0


async def propose_expired_replaced(kb: Any, project_root: Any, prior: Dict[str, Any], replaced: List[str]) -> List[str]:
    """Propose the replaced facts of re-indexed *prior* (expired) files; return the rest, which may be deleted."""
    expired_ids = {fid for meta in prior.values() for fid in (*meta.fact_ids, *meta.shared_fact_ids)}
    mine = [fid for fid in replaced if fid in expired_ids]
    if mine:
        await propose_replaced(EXPIRED, kb, project_root, prior, mine)
    return [fid for fid in replaced if fid not in expired_ids]


def _tracked_state(root: Path) -> Dict[str, Dict[str, Any]] | None:
    """The sync's own record of tracked files (relative path -> fact ids), as it is on disk now.

    ``None`` when it is missing, unreadable, unparseable or an empty map (a real sync state with files has
    entries): without it nothing can be shown to be unheld, so nothing may be deleted.
    """
    try:
        data = json.loads(root.joinpath(*_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    return {
        str(meta.get("relative_path") or path): {*meta.get("fact_ids", []), *meta.get("shared_fact_ids", [])}
        for path, meta in data.items()
        if isinstance(meta, dict)
    }


def _still_needed(kind: str, root: Path, source: str, fact_id: str, tracked: Dict[str, Any]) -> str | None:
    """Why a proposed fact must stay, or ``None``: what held at proposal time may not hold at approval."""
    if not source or source.startswith(("/", "\\")) or ".." in Path(source).parts:
        return "source path not verifiable, kept"
    if kind != EXPIRED and (root / source).exists():
        return "source is back, kept"  # a checkout or remount restored it between proposal and approval
    held = [rel for rel, ids in tracked.items() if fact_id in ids and (kind == EXPIRED or rel != source)]
    return "held by a tracked file, kept" if held else None


async def _remove_one(
    kb: Any, fact_id: str, approval: Approval, decider: uuid.UUID, source: str, tracked: Dict[str, Any] | None
) -> str | None:
    """Delete one approved fact; ``None`` when it went, else why it stayed.

    ``is_replaceable`` is deliberately not applied: a human approved this exact fact explicitly, so the
    "unmodified, created by the sync" test of the automatic path does not gate it. Protection still does.
    """
    fact = await asyncio.to_thread(kb.get_fact, fact_id)
    if not fact:
        return _GONE
    if _is_protected(fact.get("metadata") or {}):
        return "protected, kept"
    if tracked is None:
        return "tracked state unreadable, kept"
    context = approval.context or {}
    if (why := _still_needed(context.get("kind"), Path(context["project_root"]), source, fact_id, tracked)) is not None:
        return why
    details = {"approval_id": str(approval.id), "proposed_by": SYNC_AUDIT_ACTOR, "kind": context.get("kind")}
    if not await record_fact_removal(fact_id, str(decider), details):
        return "audit row not written, kept"
    result = await kb.delete_fact(fact_id)
    if isinstance(result, dict) and result.get("status") == "error":
        return str(result.get("message"))
    return None


async def execute_sync_removal(approval: Approval, session: "AsyncSession") -> None:
    """Delete exactly the facts an approved gate named, one audit row each, and record the outcome."""
    from knowledge_base import get_knowledge_base

    decider = verified_decider(approval)
    if not isinstance(decider, uuid.UUID):
        raise ValueError("the removal needs a verified human decider")
    fact_ids, sources, root = require_context(approval, "fact_ids", "sources", "project_root")
    owner = {fid: src for src, ids in sources.items() for fid in ids}
    kb = await get_knowledge_base()
    tracked = await asyncio.to_thread(_tracked_state, Path(root))
    if tracked is None:
        logger.warning("KB sync removal: the sync state is unreadable, so every proposed fact is kept")
    outcomes = [(fid, await _remove_one(kb, fid, approval, decider, owner.get(fid, ""), tracked)) for fid in fact_ids]
    stayed = [(fid, why) for fid, why in outcomes if why and why != _GONE]
    kept = [f"{fid}: {why}" for fid, why in stayed]
    removed = len(outcomes) - len(kept)
    await _release_unheld(approval, session, [fid for fid, _ in stayed])  # kept: serve it again
    await record_cleanup_outcome(
        approval,
        session,
        operation="knowledge.sync_removal",
        done=removed > 0 or not kept,
        resource=f"kb-sync:{(approval.context or {}).get(SCOPE_KEY)}",
        summary=f"Sync removal ({removed} of {len(outcomes)} facts deleted)",
        reason="; ".join(kept[:_SAMPLE]) or None,
    )


def register_sync_removal() -> None:
    """Idempotent. Server-only and admin-decided: this approves deleting stored knowledge."""
    register_post_approval_action(
        ACTION,
        execute_sync_removal,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        on_declined=release_declined_removal,
    )
