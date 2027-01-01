# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delete a knowledge collection, or the facts in one, only through an approved proposal (#21383, #17038).

``DELETE /collections/{id}`` and ``POST /collections/{id}/bulk-delete`` used to delete straight away, for any
admin caller, human or agent. They now only *propose* (``approval_type=destructive_action``, the same gate and
review as ``services.kb_wipe_action`` and ``services.claude_md_reindex_action``); the delete runs when a human
approves it in the Approvals inbox.

Three actions, one executor body. The proposal names the operation, the collection id and (for a collection delete)
whether the facts go too, plus a fact count for the approver, and NO id list. The executor takes the scope from the
approved context, refuses a proposal whose selector is not one this module builds, recomputes the fact count on the
server and refuses a count above the approved one. The knowledge base's own ``delete_collection`` and
``bulk_delete_collection_facts`` do the deleting, so the behaviour is theirs and not a second copy.

The third action (#21886) deletes exactly the facts a human selected, in no collection in particular: most facts belong
to none. Its selector is ``{operation, fact_ids}`` (the sorted ids, the only id list a proposal holds), there is no
collection identity to re-check, and the knowledge base's ``delete_selected_facts`` deletes each selected fact that
still exists from every collection it is in. The count bound still applies. Its plan also holds ``marks`` (a keyed
digest of each fact's id and text; the executor refuses, deleting nothing, when one differs or none were pinned) and
``summary`` (counts and dates for the approver). No text or title is stored. ``DELETE /knowledge-maintenance/bulk``
files this action too (#24003).

Identity and staleness. The plan records the collection's ``created_at`` and the executor refuses when it changed,
so a collection deleted and re-created under the same id after the approval is not deleted. Between the approval and
the execution there is no other window: the executor runs right after the approval commits, and an approval carries
no expiry of its own (``expires_at`` is unset on these proposals). The identity and the fact count travel into the
delete itself (``approved=``): the knowledge base checks them against the collection record and membership it reads
for that very delete, so a replacement created during the intent audit is refused. A replacement created inside the
knowledge base's own few awaited steps is not excluded: the store has no transaction across them (the same non-
atomic window the wipe documents). The plan also carries the collection ``name`` for the approver to read; it is
display only, never part of the selector and never used for scope. The "more than approved" refusal applies only
where facts are deleted (a bulk delete, or a collection delete with ``delete_facts``).

The paper trail comes first: a durable "intent" entry is committed before the delete, and no committed entry means
nothing is deleted; the outcome (completion or failure) is recorded after.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from knowledge.collection_bulk import NOT_FOUND
from knowledge.selected_delete import changed_since
from models.approval import Approval, ApprovalType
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
    refuse_more_than_approved,
    require_approved,
    run_audited_delete,
    the_only_proposer,
    write_audit,
)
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
#: How many selected fact ids the approver's description names; the plan carries all of them.
PREVIEW_FACT_IDS = 5
#: How many categories it names before "and N more".
PREVIEW_CATEGORIES = 3
_PROPOSER_PREFIX = "kb-collection-delete:"


class SelectedDeleteIncomplete(RuntimeError):
    """An approved selected-facts delete that left some facts (``failed_ids``; ``unclean_ids`` went, partly)."""

    def __init__(self, message: str, failed_ids: list[str], unclean_ids: list[str]) -> None:
        super().__init__(message)
        self.failed_ids = failed_ids
        self.unclean_ids = unclean_ids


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
    description="Deletes one knowledge collection (its records); with delete_facts set, the facts in it too.",
    audit=AuditAction.KNOWLEDGE_COLLECTION_DELETE,
    refresh_audit=AuditAction.KNOWLEDGE_COLLECTION_DELETE_REFRESH,
)
BULK_DELETE = CollectionOp(
    action="kb_collection_bulk_delete",
    operation="bulk_delete_collection_facts",
    title="Delete every fact in a knowledge collection",
    description="Deletes every fact in one knowledge collection and empties it. The collection itself stays.",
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


async def plan_collection_delete(op: CollectionOp, kb, collection_id: str, delete_facts: bool = False) -> dict | None:
    """Read only: what the approver sees. ``None`` when the collection is not found.

    ``created_at`` is the identity the executor re-checks; ``name`` is display only.
    """
    state = await collection_state(kb, collection_id)
    if state is None:
        return None
    collection, facts = state
    return {
        "selector": selector_for(op, collection_id, delete_facts),
        "facts": facts,
        "created_at": collection.get("created_at"),
        "name": collection.get("name"),
    }


async def plan_selected_facts_delete(kb, fact_ids: list[str]) -> dict:
    """Read only: what the approver sees. ``facts`` counts the selected ids that exist now (the executor's bound).

    ``marks`` pins each fact's text (the executor refuses a changed one); ``summary`` is for the approver.
    """
    preview = await selected_facts_preview(kb, fact_ids)
    return {
        "selector": documents_selector(fact_ids),
        "facts": int(preview.get("facts_to_delete") or 0),
        "marks": preview.get("marks") or {},
        "summary": preview.get("summary") or {},
        "created_at": None,
        "name": None,
    }


async def selected_facts_preview(kb, fact_ids: list[str]) -> dict:
    """The knowledge base's read-only account of the selected facts that exist now."""
    preview = await kb.delete_selected_facts(fact_ids=fact_ids, confirm=False)
    if not preview.get("success"):
        raise RuntimeError(f"the knowledge base could not count the facts: {preview.get('message')}")
    return preview


def _category_sentence(categories: dict) -> str | None:
    """The biggest categories with their counts; None when no selected fact records one."""
    if not any(categories):
        return None
    ranked = sorted(categories.items(), key=lambda item: (-item[1], item[0]))
    named = [f'"{name}" {count}' if name else f"no category {count}" for name, count in ranked[:PREVIEW_CATEGORIES]]
    rest = len(ranked) - len(named)
    return f"By category: {', '.join(named)}{f', and {rest} more categories' if rest else ''}."


def _summary_sentences(plan: dict, requester: str) -> list[str]:
    """What the approver can judge without content; a sentence whose field no fact records is left out."""
    summary = plan.get("summary") or {}
    if not summary:
        return []
    others = plan["facts"] - summary["owners"].get(requester, 0)
    sentences = [_category_sentence(summary["categories"])]
    sentences.append(f"{others} belong to someone other than the requester or have no recorded owner.")
    if summary["oldest"]:
        undated = f" ({summary['undated']} have no date)" if summary["undated"] else ""
        sentences.append(f"Created between {summary['oldest']} and {summary['newest']}{undated}.")
    return [sentence for sentence in sentences if sentence]


def _description(op: CollectionOp, plan: dict, requested_by_agent: str) -> str:
    """What the approver reads, in one paragraph: the operation, then the collection or the selected facts."""
    if op is DOCUMENTS_DELETE:
        ids = plan["selector"]["fact_ids"]
        shown = ", ".join(ids[:PREVIEW_FACT_IDS]) + (", ..." if len(ids) > PREVIEW_FACT_IDS else "")
        head = f"{op.description} Selected facts that exist now: {plan['facts']} (ids: {shown})."
        return " ".join([head, *_summary_sentences(plan, requested_by_agent.removeprefix(_PROPOSER_PREFIX))])
    return f"{op.description} Collection: {plan.get('name') or plan['selector']['collection_id']!r}."


async def _pending_proposal(session: "AsyncSession", op: CollectionOp, selector: dict) -> "Approval | None":
    return await pending_approval(session, op.action, lambda ctx: (ctx.get("plan") or {}).get("selector") == selector)


def _changed_since_asked(pending: "Approval", plan: dict) -> int:
    """How many entries' texts differ from what the waiting request pinned; 0 when it pinned none."""
    pinned = ((pending.context or {}).get("plan") or {}).get("marks")
    return len(changed_since(plan.get("marks") or {}, pinned)) if pinned else 0


async def propose(session: "AsyncSession", op: CollectionOp, requested_by: str, plan: dict) -> "Approval":
    """Raise (or reuse, plan refreshed) the one pending #17038 proposal for this selector. Deletes nothing."""
    from services.approval_gate_service import ApprovalGateService

    selector = plan["selector"]
    lock = f"{op.action}:{selector.get('collection_id', '')}"
    await the_only_proposer(session, lock)
    if (pending := await _pending_proposal(session, op, selector)) is not None:
        changed = _changed_since_asked(pending, plan)
        # Committed with the plan, so the two never disagree; "the requester" stays the one who first asked.
        pending.description = _description(op, plan, pending.requested_by_agent)
        await refresh_pending_plan(
            session,
            pending,
            requested_by,
            plan,
            what=_WHAT,
            audit_action=op.refresh_audit,
            count_labels={"facts": "facts"},
            changed_entries=changed,
        )
        return pending
    context = {"action": op.action, "requested_by": requested_by, "channel": CHANNEL_API, "plan": plan}
    return await ApprovalGateService(session).create_approval(
        title=op.title,
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=_description(op, plan, f"{_PROPOSER_PREFIX}{requested_by}"),
        requested_by_agent=f"{_PROPOSER_PREFIX}{requested_by}",
        context=context,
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


def _auditor(op: CollectionOp, approval: "Approval", self_approval: bool, selector: dict) -> Audit:
    async def audit(result: AuditResult, details: dict) -> bool:
        merged = decision_details(approval, self_approval, selector=selector, **details)
        return await write_audit(audit_log, op.audit, approval, result, merged)

    return audit


def _approved_scope(approval: "Approval") -> dict:
    """The count and the identity the approver saw; the KB checks them against the very records it deletes."""
    plan = (approval.context or {}).get("plan") or {}
    return {"facts": plan.get("facts"), "created_at": plan.get("created_at")}


def _deletes_facts(op: CollectionOp, selector: dict) -> bool:
    """A bulk delete always deletes facts; a collection delete only when asked to."""
    return op is BULK_DELETE or bool(selector.get("delete_facts"))


def _leased_collections(op: CollectionOp, kb, selector: dict) -> list[str]:
    """The Chroma collection whose delete lease this delete needs (#21945): none when no fact is deleted."""
    return [kb.chromadb_collection] if op is DOCUMENTS_DELETE or _deletes_facts(op, selector) else []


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


async def _run_selected_delete(kb, selector: dict, approved: dict) -> tuple[int, list[str]]:
    """The knowledge base's delete of the selected facts: how many were deleted, and whose clean-up is not complete."""
    result = await kb.delete_selected_facts(fact_ids=selector["fact_ids"], confirm=True, approved=approved)
    unclean = result.get("unclean") or []
    if not result.get("success"):
        message = f"the knowledge base refused the deletion: {result.get('message')}"
        raise SelectedDeleteIncomplete(message, result.get("errors") or [], unclean)
    return int(result.get("deleted_count") or 0), unclean


async def _run_delete(op: CollectionOp, kb, selector: dict, approved: dict) -> tuple[int, list[str]]:
    """Run the knowledge base's own delete; returns the facts deleted and the ids whose clean-up is not complete.

    ``approved`` bounds the membership the delete itself reads, so a fact added after the count check cannot be
    deleted with the approved ones: the knowledge base refuses (deleting nothing) when its own read is larger.
    """
    if op is DOCUMENTS_DELETE:
        return await _run_selected_delete(kb, selector, approved)
    cid = selector["collection_id"]
    if op is DELETE:
        result = await kb.delete_collection(collection_id=cid, delete_facts=selector["delete_facts"], approved=approved)
    else:
        result = await kb.bulk_delete_collection_facts(collection_id=cid, confirm=True, approved=approved)
    if not result.get("success"):
        raise RuntimeError(f"the knowledge base refused the deletion: {result.get('message')}")
    return int(result.get("facts_deleted" if op is DELETE else "deleted_count") or 0), []


async def _refuse_changed(approval: "Approval", audit: Audit, marks: dict) -> None:
    """Delete nothing when a selected fact's text is not the one the proposal was filed with (#24003)."""
    changed = changed_since(marks, ((approval.context or {}).get("plan") or {}).get("marks"))
    if not changed:
        return
    await audit("failed", {"phase": "refused", "changed_ids": changed})
    raise ActionRefused(
        f"approval {approval.id}: {len(changed)} of the selected facts changed since they were proposed; "
        "nothing was deleted. Re-propose."
    )


async def _guarded_selected(approval: "Approval", kb, selector: dict, audit: Audit) -> int:
    """The selected facts that exist now, after the count and text checks; refuses (deleting nothing) otherwise."""
    preview = await selected_facts_preview(kb, selector["fact_ids"])
    found = int(preview.get("facts_to_delete") or 0)
    if found == 0:
        raise ActionRefused(f"approval {approval.id}: none of the selected facts exist any more; nothing was deleted")
    await refuse_more_than_approved(
        audit,
        approval,
        found,
        count_key="facts",
        unit="facts",
        refused_details=lambda approved, now: {"approved": approved, "found": now},
    )
    await _refuse_changed(approval, audit, preview.get("marks") or {})
    return found


async def _guarded_state(op: CollectionOp, approval: "Approval", kb, selector: dict, audit: Audit) -> int:
    """The facts in scope now, after the identity and the count checks; refuses (deleting nothing) otherwise."""
    if op is DOCUMENTS_DELETE:
        return await _guarded_selected(approval, kb, selector, audit)
    state = await collection_state(kb, selector["collection_id"])
    if state is None:
        raise ActionRefused(f"approval {approval.id}: collection {selector['collection_id']!r} no longer exists")
    await _refuse_recreated(approval, audit, state[0])
    if _deletes_facts(op, selector):
        await refuse_more_than_approved(
            audit,
            approval,
            state[1],
            count_key="facts",
            unit="facts",
            refused_details=lambda approved, found: {"approved": approved, "found": found},
        )
    return state[1]


def _failure_details(exc: BaseException) -> dict:
    """The failure entry's fields: the error's type, and the ids the delete named."""
    named = {key: getattr(exc, key, None) for key in ("failed_ids", "unclean_ids")}
    return {"error": type(exc).__name__, **{key: ids for key, ids in named.items() if ids}}


def _completion_details(done: tuple[int, list[str]]) -> dict:
    deleted, unclean = done
    return {"deleted": deleted, **({"unclean_ids": unclean} if unclean else {})}


async def _note_ids(approval: "Approval", session: "AsyncSession", failed: list[str], unclean: list[str]) -> None:
    """Name on the approval what was not deleted and, apart from it, what was but left something behind."""
    if failed:
        await add_system_comment(approval, session, f"Could not delete: {', '.join(failed)}")
    if unclean:
        body = f"Deleted, but its clean-up was not complete: {', '.join(unclean)}"
        await add_system_comment(approval, session, body)


async def _refuse_unpinned(approval: "Approval", session: "AsyncSession", audit: Audit) -> None:
    """A selected-facts request filed before texts were pinned cannot be checked: nothing is deleted."""
    if "marks" in ((approval.context or {}).get("plan") or {}):
        return
    why = "This request was filed before the texts of its facts were pinned; nothing was deleted. File it again."
    await audit("failed", {"phase": "refused", "reason": "texts_not_pinned"})
    await add_system_comment(approval, session, why)
    raise ActionRefused(f"approval {approval.id}: {why}")


def _approved_for(op: CollectionOp, approval: "Approval") -> dict:
    """``_approved_scope``, plus the text marks for a selected-facts delete (none approved refuses them all)."""
    if op is not DOCUMENTS_DELETE:
        return _approved_scope(approval)
    marks = ((approval.context or {}).get("plan") or {}).get("marks") or {}
    return {**_approved_scope(approval), "marks": marks}


async def execute(op: CollectionOp, approval: "Approval", session: "AsyncSession") -> None:
    """Delete the approved scope: intent entry first, then the delete, then the outcome."""
    require_approved(approval, op.action, "the deletion")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the deletion is refused")
    self_approval = await _review(approval, session)
    selector = _check_scope(op, approval)
    kb, audit = await _kb(), _auditor(op, approval, self_approval, selector)
    if op is DOCUMENTS_DELETE:
        await _refuse_unpinned(approval, session, audit)
    facts = await _guarded_state(op, approval, kb, selector, audit)
    try:
        deleted, unclean = await run_audited_delete(
            approval,
            op.audit,
            what="the deletion",
            intent={"facts": facts},
            delete=lambda: _run_delete(op, kb, selector, _approved_for(op, approval)),
            failure=_failure_details,
            completion=_completion_details,
            details=lambda fields: decision_details(approval, self_approval, selector=selector, **fields),
            collections=_leased_collections(op, kb, selector),
        )
    except SelectedDeleteIncomplete as exc:
        await _note_ids(approval, session, exc.failed_ids, exc.unclean_ids)
        raise
    suffix = " (self-approved by the only admin)." if self_approval else "."
    await add_system_comment(approval, session, f"Ran {op.operation}: {deleted} facts deleted{suffix}")
    await _note_ids(approval, session, [], unclean)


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
