# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete a knowledge collection, or the facts in one, only through an approved proposal (#21383, #17038).

``DELETE /collections/{id}`` and ``POST /collections/{id}/bulk-delete`` used to delete straight away, for any
admin caller, human or agent. They now only *propose* (``approval_type=destructive_action``, the same gate and
review as ``services.kb_wipe_action`` and ``services.claude_md_reindex_action``); the delete runs when a human
approves it in the Approvals inbox.

Three actions, one executor body. Where facts are deleted, the proposal lists them as entries: each id with the
fingerprint it had (``services.kb_listed_entries``, the same list the maintenance proposals carry). The executor
takes the scope from the approved context, refuses a proposal whose selector is not one this module builds, and hands
the list to the knowledge base, which deletes a fact only while it is still as listed. A fact that changed, is gone,
or left the collection stays as it is and is named on the approval; a fact that joined later is not touched. A
proposal filed before the list existed is refused and has to be asked for again.

A collection delete with its facts removes the collection only when no fact is left in it. The third action (#21886)
deletes facts a human selected, in no collection in particular: most facts belong to none. Its selector is
``{operation, fact_ids}`` (the sorted ids that were asked for). A fact is taken out of its collections only once it is
gone.

Identity. The plan records the collection's ``created_at`` and the executor refuses when it changed, so a collection
deleted and re-created under the same id after the approval is not deleted. The identity travels into the delete
itself (``approved=``): the knowledge base checks it against the record it reads for that very delete. A replacement
created inside the knowledge base's own few awaited steps is not excluded: the store has no transaction across them
(the same non-atomic window the wipe documents). The plan also carries the collection ``name`` for the approver to
read; it is display only, never part of the selector and never used for scope.

The paper trail comes first: a durable "intent" entry is committed before the delete, and no committed entry means
nothing is deleted; the outcome (completion or failure) is recorded after.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from autobot_shared.risk_tier import RiskTier
from knowledge.collection_bulk import NOT_FOUND
from models.approval import Approval, ApprovalSource, ApprovalType
from services.approval_execution import (
    ActionRefused,
    add_system_comment,
    register_post_approval_action,
    verified_decider,
)
from services.audit.taxonomy import AuditAction
from services.audit_logger import AuditResult, audit_log
from services.kb_approved_delete import (
    Audit,
    pending_approval,
    require_approved,
    run_audited_delete,
    the_only_proposer,
    write_audit,
)
from services.kb_listed_entries import FACT, are_entries, audit_lists, first_entries, left_text, named, prints_of
from services.kb_wipe_action import (
    CHANNEL_API,
    decision_details,
    refresh_pending_plan,
    review_kb_proposal,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

#: The one collection/fact id format; the collection routes validate with it too.
COLLECTION_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
#: The production module that PROPOSES these actions (#17315).
PROPOSED_BY = "services.kb_collection_delete_action"
_WHAT = "the knowledge collection deletion"
#: What an approval filed before proposals listed their facts says (#21383).
_ASK_AGAIN = "Nothing was deleted: this request is older than the list of facts it needs. Ask for the deletion again."


@dataclass(frozen=True)
class CollectionOp:
    action: str  # the ``context["action"]`` value a proposal names to route here
    operation: str  # the knowledge-base method the executor runs
    title: str
    description: str
    audit: AuditAction
    refresh_audit: AuditAction


DELETE = CollectionOp(
    action="kb_collection_delete",
    operation="delete_collection",
    title="Delete a knowledge collection",
    description=(
        "Deletes one knowledge collection (its records); with delete_facts set, the facts in it too. "
        "A collection in which a fact is left then stays."
    ),
    audit=AuditAction.KNOWLEDGE_COLLECTION_DELETE,
    refresh_audit=AuditAction.KNOWLEDGE_COLLECTION_DELETE_REFRESH,
)
BULK_DELETE = CollectionOp(
    action="kb_collection_bulk_delete",
    operation="bulk_delete_collection_facts",
    title="Delete every fact in a knowledge collection",
    description="Deletes the facts in one knowledge collection. The collection itself stays.",
    audit=AuditAction.KNOWLEDGE_COLLECTION_BULK_DELETE,
    refresh_audit=AuditAction.KNOWLEDGE_COLLECTION_BULK_DELETE_REFRESH,
)
#: Delete exactly the selected facts, from every collection they belong to (#21886). Its audit entries are the
#: bulk-delete ones (the selector in their details tells them apart); distinct actions are a follow-up.
DOCUMENTS_DELETE = CollectionOp(
    action="kb_documents_delete",
    operation="delete_selected_facts",
    title="Delete selected knowledge facts",
    description=(
        "Deletes the selected facts. Each selected fact is deleted from every collection it belongs to; "
        "the collections themselves stay."
    ),
    audit=AuditAction.KNOWLEDGE_COLLECTION_BULK_DELETE,
    refresh_audit=AuditAction.KNOWLEDGE_COLLECTION_BULK_DELETE_REFRESH,
)
OPS = (DELETE, BULK_DELETE, DOCUMENTS_DELETE)


def documents_selector(fact_ids: list[str]) -> dict:
    """The scope of a selected-facts proposal: the sorted, de-duplicated ids and no collection."""
    return {"operation": DOCUMENTS_DELETE.operation, "fact_ids": sorted(set(fact_ids))}


def selector_for(op: CollectionOp, collection_id: str, delete_facts: bool = False) -> dict:
    """The scope a proposal names: the only shape the executor accepts."""
    selector: dict = {"operation": op.operation, "collection_id": collection_id}
    if op is DELETE:
        selector["delete_facts"] = bool(delete_facts)
    return selector


async def _kb():
    from knowledge_factory import get_knowledge_base_async

    kb = await get_knowledge_base_async()
    if kb is None:
        raise RuntimeError("the knowledge base is not initialised; nothing was deleted")
    return kb


def _is_missing(result: dict) -> bool:
    """Whether a failed KB answer is the structured not-found one (and not that the store failed)."""
    return result.get("code") == NOT_FOUND


async def collection_state(kb, collection_id: str) -> tuple[dict, int] | None:
    """The collection record and its fact count now (read only).

    ``None`` only when the collection does not exist; any other failure (store unavailable) raises.
    """
    found = await kb.get_collection(collection_id=collection_id)
    if not found.get("success"):
        if _is_missing(found):
            return None
        raise RuntimeError(f"the knowledge base could not read the collection: {found.get('message')}")
    preview = await kb.bulk_delete_collection_facts(collection_id=collection_id, confirm=False)
    if not preview.get("success"):
        raise RuntimeError(f"the knowledge base could not count the facts: {preview.get('message')}")
    return (found.get("collection") or {}), int(preview.get("facts_to_delete") or 0)


async def count_collection_facts(kb, collection_id: str) -> int | None:
    """Facts in the collection now; ``None`` when the collection does not exist."""
    state = await collection_state(kb, collection_id)
    return None if state is None else state[1]


def _deletes_facts(op: CollectionOp, selector: dict) -> bool:
    """Whether facts go: always, except for a collection delete that was not asked to."""
    return op is not DELETE or bool(selector.get("delete_facts"))


def _listing(prints: dict[str, str]) -> dict:
    """The facts a plan lists, how many they are, and how many more are left for a later request."""
    listed, remaining = first_entries([[FACT, ident, prints[ident]] for ident in sorted(prints)])
    return {"facts": len(listed), "remaining": remaining, "entries": listed}


async def plan_collection_delete(op: CollectionOp, kb, collection_id: str, delete_facts: bool = False) -> dict | None:
    """Read only: what the approver sees. ``None`` when the collection is not found.

    ``created_at`` is the identity the executor re-checks; ``name`` is display only.
    """
    state = await collection_state(kb, collection_id)
    if state is None:
        return None
    collection, facts = state
    selector = selector_for(op, collection_id, delete_facts)
    identity = {"created_at": collection.get("created_at"), "name": collection.get("name")}
    if not _deletes_facts(op, selector):
        return {"selector": selector, "facts": facts, **identity}
    return {"selector": selector, **_listing(await kb.collection_fact_fingerprints(collection_id)), **identity}


async def plan_selected_facts_delete(kb, fact_ids: list[str]) -> dict:
    """Read only: what the approver sees. ``entries`` holds the selected facts that exist now."""
    listing = _listing(await kb.fact_fingerprints(fact_ids))
    return {"selector": documents_selector(fact_ids), **listing, "created_at": None, "name": None}


async def selected_facts_count(kb, fact_ids: list[str]) -> int:
    """How many of the selected facts exist now (read only)."""
    return len(await kb.fact_fingerprints(fact_ids))


def _description(op: CollectionOp, plan: dict) -> str:
    """What the approver reads: the operation, the collection, and which facts go."""
    collection = plan.get("name") or plan["selector"].get("collection_id")
    where = "" if op is DOCUMENTS_DELETE else f" Collection: {collection!r}."
    if "entries" not in plan:
        return f"{op.description}{where}"
    shown = named([ident for _, ident, _ in plan["entries"]])
    more = plan["remaining"]
    rest = f" {more} more facts are not in this request; they can be asked for once it is decided." if more else ""
    return (
        f"{op.description}{where} Facts that exist now: {plan['facts']} (ids: {shown}). Each is checked again when the "
        f"approval runs; one that changed or is gone is left.{rest}"
    )


async def _pending_proposal(session: "AsyncSession", op: CollectionOp, selector: dict) -> "Approval | None":
    return await pending_approval(session, op.action, lambda ctx: (ctx.get("plan") or {}).get("selector") == selector)


async def propose(
    session: "AsyncSession", op: CollectionOp, requested_by: str, plan: dict, *, owner: str
) -> "Approval":
    """Raise (or reuse, plan refreshed) the one pending #17038 proposal for this selector. Deletes nothing."""
    from services.approval_gate_service import ApprovalGateService

    selector = plan["selector"]
    lock = f"{op.action}:{selector.get('collection_id', '')}"
    await the_only_proposer(session, lock)
    if (pending := await _pending_proposal(session, op, selector)) is not None:
        await refresh_pending_plan(
            session,
            pending,
            requested_by,
            plan,
            what=_WHAT,
            audit_action=op.refresh_audit,
            count_labels={"facts": "facts"},
        )
        return pending
    context = {"action": op.action, "requested_by": requested_by, "channel": CHANNEL_API, "plan": plan}
    return await ApprovalGateService(session).create_approval(
        title=op.title,
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=_description(op, plan),
        requested_by_agent=f"kb-collection-delete:{requested_by}",
        context=context,
        source=ApprovalSource.KNOWLEDGE_DELETE.value,
        risk_tier=RiskTier.HIGH.value,
        owner_user=owner,
    )


async def _review(approval: "Approval", session: "AsyncSession") -> bool:
    return await review_kb_proposal(approval, session, _WHAT)


def _documents_scope_valid(selector) -> bool:
    """A selected-facts selector is exactly ``documents_selector`` of a non-empty list of well-formed ids."""
    ids = selector.get("fact_ids") if isinstance(selector, dict) else None
    ok = isinstance(ids, list) and bool(ids) and all(isinstance(i, str) and COLLECTION_ID_RE.match(i) for i in ids)
    return ok and selector == documents_selector(ids)


def _check_scope(op: CollectionOp, approval: "Approval") -> dict:
    """The approved selector, refused unless it is exactly one this module builds; the scope is never the client's."""
    plan = (approval.context or {}).get("plan")
    selector = plan.get("selector") if isinstance(plan, dict) else None
    if op is DOCUMENTS_DELETE:
        if not _documents_scope_valid(selector):
            raise ActionRefused(f"approval {approval.id} names a different selector; the deletion is refused")
        return selector
    cid = selector.get("collection_id") if isinstance(selector, dict) else None
    valid = isinstance(cid, str) and COLLECTION_ID_RE.match(cid) is not None
    if not valid or selector != selector_for(op, cid, (selector or {}).get("delete_facts", False)):
        raise ActionRefused(f"approval {approval.id} names a different selector; the deletion is refused")
    return selector


def _approved_facts(op: CollectionOp, approval: "Approval", selector: dict) -> dict[str, str] | None:
    """The listed facts with their fingerprints; ``None`` for a proposal filed before proposals listed them."""
    if not _deletes_facts(op, selector):
        return {}
    entries = approval.context["plan"].get("entries")
    if entries is None:
        return None
    listed = prints_of(entries, FACT) if are_entries(entries) else {}
    asked = op is not DOCUMENTS_DELETE or set(listed) <= set(selector["fact_ids"])
    if not (are_entries(entries) and len(listed) == len(entries) and asked):
        raise ActionRefused(
            f"approval {approval.id} carries a list this module does not build; the deletion is refused"
        )
    return listed


def _auditor(op: CollectionOp, approval: "Approval", self_approval: bool, selector: dict) -> Audit:
    async def audit(result: AuditResult, details: dict) -> bool:
        merged = decision_details(approval, self_approval, selector=selector, **details)
        return await write_audit(audit_log, op.audit, approval, result, merged)

    return audit


def _leased_collections(op: CollectionOp, kb, selector: dict) -> list[str]:
    """The Chroma collection whose delete lease this delete needs (#21945): none when no fact is deleted."""
    return [kb.chromadb_collection] if _deletes_facts(op, selector) else []


async def _refuse_recreated(approval: "Approval", audit: Audit, collection: dict) -> None:
    """Delete nothing when the collection is not the one that was approved (deleted and re-created under its id)."""
    approved = ((approval.context or {}).get("plan") or {}).get("created_at")
    if approved is not None and approved == collection.get("created_at"):
        return
    await audit(
        "failed",
        {"phase": "refused", "approved_created_at": approved, "found_created_at": collection.get("created_at")},
    )
    raise ActionRefused(
        f"approval {approval.id} names a collection that changed since it was approved; nothing was deleted"
    )


async def _require_same_collection(op: CollectionOp, approval: "Approval", kb, selector: dict, audit: Audit) -> None:
    """Refuse (deleting nothing) when the approved collection is gone or is another one under the same id."""
    if op is DOCUMENTS_DELETE:
        return
    state = await collection_state(kb, selector["collection_id"])
    if state is None:
        raise ActionRefused(f"approval {approval.id}: collection {selector['collection_id']!r} no longer exists")
    await _refuse_recreated(approval, audit, state[0])


async def _run_delete(op: CollectionOp, kb, selector: dict, created_at: str | None, listed: dict[str, str]) -> dict:
    """The knowledge base's own delete, held to the listed facts and to the collection that was approved."""
    if op is DOCUMENTS_DELETE:
        return {"success": True, **await kb.delete_selected_facts(listed)}
    cid, approved = selector["collection_id"], {"created_at": created_at, "listed": listed}
    if op is DELETE:
        return await kb.delete_collection(collection_id=cid, delete_facts=selector["delete_facts"], approved=approved)
    return await kb.bulk_delete_collection_facts(collection_id=cid, confirm=True, approved=approved)


async def _apply(
    op: CollectionOp, kb, selector: dict, created_at: str | None, listed: dict[str, str], outcome: dict
) -> None:
    """Delete, and note in *outcome* what went and what stayed; raises when anything failed."""
    result = await _run_delete(op, kb, selector, created_at, listed)
    outcome.update(
        {name: result.get(f"{name}_ids", []) for name in ("deleted", "left", "failed", "not_unlinked")},
        staying=result.get("facts_staying", 0),
    )
    if not result.get("success"):
        raise RuntimeError(f"the knowledge base refused the deletion: {result.get('message')}")
    if outcome["failed"]:
        raise RuntimeError(f"only {len(outcome['deleted'])} of {len(listed)} approved facts were deleted")
    if outcome["not_unlinked"]:
        raise RuntimeError("the facts were deleted, but not every collection could be brought up to date")


def _outcome_fields(outcome: dict) -> dict:
    """What an outcome entry says: how many facts went, and every id by what became of it."""
    ids = {
        f"{name}_ids": audit_lists(outcome[name])
        for name in ("deleted", "left", "failed", "not_unlinked")
        if outcome.get(name)
    }
    return {"deleted": len(outcome.get("deleted", [])), **ids}


def _report(op: CollectionOp, outcome: dict, self_approval: bool) -> str:
    suffix = " (self-approved by the only admin)" if self_approval else ""
    kept = (
        f" The collection stays: {outcome['staying']} facts are in it." if op is DELETE and outcome["staying"] else ""
    )
    return f"Ran {op.operation}: {len(outcome['deleted'])} facts deleted{suffix}.{left_text(outcome['left'])}{kept}"


async def _refuse_unlisted(approval: "Approval", session: "AsyncSession", audit: Audit) -> None:
    """End an approval whose proposal lists no facts: nothing is deleted, and the approval says to ask again."""
    await audit("failed", {"phase": "refused", "reason": "no list of facts"})
    await add_system_comment(approval, session, _ASK_AGAIN)
    raise ActionRefused(f"approval {approval.id} lists no facts; nothing was deleted. Re-propose.")


async def execute(op: CollectionOp, approval: "Approval", session: "AsyncSession") -> None:
    """Delete the approved scope: intent entry first, then the delete, then the outcome."""
    require_approved(approval, op.action, "the deletion")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the deletion is refused")
    self_approval = await _review(approval, session)
    selector = _check_scope(op, approval)
    listed = _approved_facts(op, approval, selector)
    audit = _auditor(op, approval, self_approval, selector)
    if listed is None:
        return await _refuse_unlisted(approval, session, audit)
    kb, outcome = await _kb(), {}
    await _require_same_collection(op, approval, kb, selector, audit)
    await run_audited_delete(
        approval,
        op.audit,
        what="the deletion",
        intent={"facts": len(listed), "ids": audit_lists(list(listed))},
        delete=lambda: _apply(op, kb, selector, approval.context["plan"].get("created_at"), listed, outcome),
        failure=lambda exc: {"error": type(exc).__name__, **_outcome_fields(outcome)},
        completion=lambda _: _outcome_fields(outcome),
        details=lambda fields: decision_details(approval, self_approval, selector=selector, **fields),
        collections=_leased_collections(op, kb, selector),
    )
    await add_system_comment(approval, session, _report(op, outcome, self_approval))


async def execute_collection_delete_action(approval: "Approval", session: "AsyncSession") -> None:
    await execute(DELETE, approval, session)


async def execute_collection_bulk_delete_action(approval: "Approval", session: "AsyncSession") -> None:
    await execute(BULK_DELETE, approval, session)


async def execute_documents_delete_action(approval: "Approval", session: "AsyncSession") -> None:
    await execute(DOCUMENTS_DELETE, approval, session)


def register_collection_delete_actions() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler. Server-only, admin-only."""
    handlers = {
        DELETE: execute_collection_delete_action,
        BULK_DELETE: execute_collection_bulk_delete_action,
        DOCUMENTS_DELETE: execute_documents_delete_action,
    }
    for op, handler in handlers.items():
        register_post_approval_action(
            op.action,
            handler,
            proposed_by=PROPOSED_BY,
            server_only=True,
            admin_only=True,
            review=_review,
        )
