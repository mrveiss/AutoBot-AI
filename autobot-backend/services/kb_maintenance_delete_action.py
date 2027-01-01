# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge maintenance removes data only through an approved proposal (#21383, #17038).

``DELETE /orphans``, ``DELETE /session-orphans``, ``POST /deduplicate`` and ``POST /cleanup`` propose here. The
proposal lists every entry with a fingerprint. After a person approves it, each entry is judged again with the same
scan (``services.kb_maintenance_candidates``): one that changed or is no longer a candidate is left and reported.
The delete looks once more, so a fact written in between is left as well. Nothing that was not proposed is touched.
The knowledge base's own ``bulk_delete`` and ``cleanup`` do the work, and the paper trail is the shared one
(``services.kb_approved_delete``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.risk_tier import RiskTier
from models.approval import Approval, ApprovalComment, ApprovalSource, ApprovalType
from services.approval_execution import ActionRefused, register_post_approval_action, verified_decider
from services.audit.taxonomy import AuditAction
from services.audit_logger import AuditResult, audit_log
from services.kb_approved_delete import (
    audit_failure,
    no_proposal_while,
    pending_approval,
    require_approved,
    run_audited_delete,
    the_only_proposer,
    write_audit,
)
from services.kb_maintenance_candidates import (
    CLEANUP,
    EMPTY_FACT,
    FACT,
    MALFORMED,
    SELECTOR_OPTIONS,
    TAG,
    find_candidates,
    judge_maintenance_entries,
    maintenance_selector,
)
from services.kb_wipe_action import CHANNEL_API, decision_details, review_kb_proposal

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

ACTION = "kb_maintenance_delete"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.kb_maintenance_delete_action"
_WHAT = "the knowledge maintenance deletion"
#: How many ids the approver's description and the outcome comment name; the plan and the audit carry all.
PREVIEW_IDS = 5
#: Most entries one proposal lists; the answer and the description say how many more there are.
PROPOSAL_MAX: int = env_int_clamped("AUTOBOT_KB_MAINTENANCE_PROPOSAL_MAX", 500, 1, 10_000)
#: Ids per list in an audit entry.
_AUDIT_CHUNK = 100

_TITLES = {
    "orphans": "Delete facts whose source file is gone",
    "session_orphans": "Delete facts of deleted chats",
    "duplicates": "Delete duplicate knowledge facts",
    "cleanup": "Clean up the knowledge base (empty facts, orphaned tags, broken metadata)",
}


#: What the approver has to know about one operation, beside the count.
_NOTES = {
    "session_orphans": (
        " A chat counts as deleted when neither its file nor an older transcript of it is found. If chats are missing "
        "that should be there, refuse this and look at the chat folders first."
    ),
}


def build_maintenance_plan(selector: dict, entries: list[list[str]]) -> dict:
    """What the approver sees and the executor is bound to: at most :data:`PROPOSAL_MAX` entries."""
    listed = entries[:PROPOSAL_MAX]
    return {"selector": selector, "entries": listed, "total": len(listed), "remaining": len(entries) - len(listed)}


def _named(ids: list[str]) -> str:
    return ", ".join(ids[:PREVIEW_IDS]) + (", ..." if len(ids) > PREVIEW_IDS else "")


def _description(plan: dict) -> str:
    ids = [ident for _, ident, _ in plan["entries"]]
    more = plan["remaining"]
    rest = f" {more} more are not in this proposal; they can be proposed once it is decided." if more else ""
    return (
        f"{_TITLES[plan['selector']['operation']]}: {plan['total']} entries ({_named(ids)}). Each is checked again "
        f"when the approval runs; one that changed or no longer qualifies is left.{rest}"
        f"{_NOTES.get(plan['selector']['operation'], '')}"
    )


async def undecided_maintenance_proposal(session: "AsyncSession", operation: str) -> "Approval | None":
    """The proposal of *operation* that is pending or sent back, holding other requests off until this one ends."""
    await the_only_proposer(session, f"{ACTION}:{operation}")

    def _same(context: dict) -> bool:
        return ((context.get("plan") or {}).get("selector") or {}).get("operation") == operation

    return await pending_approval(session, ACTION, _same, or_sent_back=True)


async def propose_maintenance_delete(session: "AsyncSession", requested_by: str, owner: str, plan: dict) -> "Approval":
    """Raise a proposal; the caller has made sure none is undecided. Deletes nothing."""
    from services.approval_gate_service import ApprovalGateService

    context = {"action": ACTION, "requested_by": requested_by, "channel": CHANNEL_API, "plan": plan}
    return await ApprovalGateService(session).create_approval(
        title=_TITLES[plan["selector"]["operation"]],
        approval_type=ApprovalType.DESTRUCTIVE_ACTION.value,
        description=_description(plan),
        requested_by_agent=f"kb-maintenance:{requested_by}",
        context=context,
        source=ApprovalSource.KNOWLEDGE_DELETE.value,
        risk_tier=RiskTier.HIGH.value,
        owner_user=owner,
    )


def _is_entry(entry: Any) -> bool:
    return isinstance(entry, list) and len(entry) == 3 and all(isinstance(part, str) for part in entry)


def _check_plan(approval: "Approval") -> tuple[dict, list[list[str]]]:
    """The approved selector and entries, refused unless this module could have written them."""
    context: Any = approval.context or {}
    stored = context.get("plan")
    plan: dict = stored if isinstance(stored, dict) else {}
    found, entries = plan.get("selector"), plan.get("entries")
    selector: dict = found if isinstance(found, dict) else {}
    operation = str(selector.get("operation"))
    options = SELECTOR_OPTIONS.get(operation)
    if (
        options is None
        or not all(name in selector for name in options)
        or selector != maintenance_selector(operation, **{name: selector[name] for name in options})
    ):
        raise ActionRefused(f"approval {approval.id} names a different selector; the deletion is refused")
    if not (isinstance(entries, list) and all(_is_entry(entry) for entry in entries)):
        raise ActionRefused(f"approval {approval.id} carries no list of entries; the deletion is refused")
    return selector, entries


async def _kb():
    from knowledge_factory import get_knowledge_base_async

    kb = await get_knowledge_base_async()
    if kb is None:
        raise RuntimeError("the knowledge base is not initialised; nothing was deleted")
    return kb


def _ids(entries: list[list[str]], kind: str) -> list[str]:
    return [ident for k, ident, _ in entries if k == kind]


def _prints(entries: list[list[str]], kind: str) -> dict[str, str]:
    """The ids of one kind, each with the fingerprint it was approved with."""
    return {ident: fingerprint for k, ident, fingerprint in entries if k == kind}


def _label(kind: str, ident: str) -> str:
    return f"tag:{ident}" if kind == TAG else ident


def _chunked(items: list) -> list[list]:
    return [items[start : start + _AUDIT_CHUNK] for start in range(0, len(items), _AUDIT_CHUNK)]


_CLEANUP_ENTRIES = {"empty_facts": EMPTY_FACT, "malformed_metadata": MALFORMED, "orphaned_tags": TAG}


async def _apply_cleanup(kb: Any, selector: dict, eligible: list[list[str]], outcome: dict) -> list[str]:
    """The knowledge base's clean-up, held to the eligible entries; returns the labels that failed.

    What went through lands in *outcome* even when the clean-up raises part way.
    """
    approved: dict[str, Any] = {name: _ids(eligible, kind) for name, kind in _CLEANUP_ENTRIES.items()}
    approved["empty_facts"] = _prints(eligible, EMPTY_FACT)
    options = {name: selector[name] for name in SELECTOR_OPTIONS[CLEANUP]}
    done: dict[str, list[str]] = {}
    try:
        result = await kb.cleanup(**options, dry_run=False, approved=approved, done=done)
    finally:
        outcome["done"] = [_label(_CLEANUP_ENTRIES[name], i) for name, ids in done.items() for i in ids]
    if result.get("status") != "success":
        raise RuntimeError("the knowledge base could not run the clean-up")
    return [_label(kind, i) for name, kind in _CLEANUP_ENTRIES.items() for i in result["failed"][name]]


async def _apply(kb: Any, selector: dict, eligible: list[list[str]], outcome: dict) -> None:
    """Delete (or repair) the eligible entries; raises when any of them failed (#21945).

    One that someone else changed or removed in the meantime is neither: it stays as it is and is reported as left.
    """
    if not eligible:
        return
    wanted = [_label(kind, ident) for kind, ident, _ in eligible]
    if selector["operation"] == CLEANUP:
        failed = await _apply_cleanup(kb, selector, eligible, outcome)
    else:
        result = await kb.bulk_delete(_prints(eligible, FACT))
        outcome["done"], failed = result.get("deleted_ids", []), result.get("failed_ids", wanted)
    done = outcome["done"]
    accounted = {*done, *failed}
    outcome.update(failed=failed, left=[label for label in wanted if label not in accounted])
    if failed:
        raise RuntimeError(f"only {len(done)} of {len(eligible)} approved entries went through")


def _report(outcome: dict, skipped: list[dict], self_approval: bool) -> str:
    named = [s["id"] for s in skipped] + outcome["left"]
    left = f" Left as they are: {len(named)} ({_named(named)})." if named else ""
    suffix = " (self-approved by the only admin)" if self_approval else ""
    return f"Knowledge maintenance: {len(outcome['done'])} entries removed or repaired{suffix}.{left}"


def _audit_fields(approved: list[list[str]], skipped: list[dict], outcome: dict) -> dict:
    """What an outcome entry says: the ids that went through, and every approved one that did not."""
    done = set(outcome["done"])
    left = [_label(kind, ident) for kind, ident, _ in approved if _label(kind, ident) not in done]
    return {
        "applied": len(done),
        "done_ids": _chunked(outcome["done"]),
        "left_ids": _chunked(left),
        "skipped": _chunked(skipped),
    }


async def _judge_again(
    approval: "Approval", self_approval: bool, selector: dict, approved: list[list[str]]
) -> tuple[Any, list[list[str]], list[dict]]:
    """The knowledge base, and the approved entries judged anew. A failed read is a failure, never "nothing"."""
    try:
        kb = await _kb()
        current, _ = await find_candidates(kb, selector)
    except Exception as exc:

        async def _audit(result: AuditResult, details: dict) -> bool:
            action = AuditAction.KNOWLEDGE_MAINTENANCE_DELETE
            return await write_audit(audit_log, action, approval, result, details)

        fields = _audit_fields(approved, [], {"done": []})
        details = decision_details(
            approval, self_approval, selector=selector, phase="scan", error=type(exc).__name__, **fields
        )
        await audit_failure(_audit, approval, details, "knowledge maintenance", logger)
        raise
    return (kb, *judge_maintenance_entries(current, approved))


def _touched_collections(kb: Any, eligible: list[list[str]]) -> list[str]:
    """The Chroma collection whose delete lease is needed: only when a fact is deleted or rewritten."""
    return [kb.chromadb_collection] if any(kind != TAG for kind, _, _ in eligible) else []


async def _delete_judged(
    approval: "Approval", self_approval: bool, selector: dict, approved: list[list[str]]
) -> tuple[dict, list[dict]]:
    """Judge the approved entries again, then delete: intent entry first, then the outcome."""
    kb, eligible, skipped = await _judge_again(approval, self_approval, selector, approved)
    outcome: dict = {"done": [], "failed": [], "left": []}

    async def _delete() -> None:
        await _apply(kb, selector, eligible, outcome)

    def _fields(exc: BaseException) -> dict:
        return {"error": type(exc).__name__, **_audit_fields(approved, skipped, outcome)}

    ids = _chunked([_label(kind, ident) for kind, ident, _ in eligible])
    await run_audited_delete(
        approval,
        AuditAction.KNOWLEDGE_MAINTENANCE_DELETE,
        what="the deletion",
        intent={"approved": len(approved), "eligible": len(eligible), "ids": ids},
        delete=_delete,
        failure=_fields,
        completion=lambda _: _audit_fields(approved, skipped, outcome),
        details=lambda fields: decision_details(approval, self_approval, selector=selector, **fields),
        cancelled=_fields,
        collections=_touched_collections(kb, eligible),
    )
    return outcome, skipped


async def execute_maintenance_delete(approval: "Approval", session: "AsyncSession") -> None:
    """Delete what an approved proposal lists and is still so, and say on the approval what was left."""
    require_approved(approval, ACTION, "the deletion")
    if verified_decider(approval) is None:
        raise ActionRefused(f"approval {approval.id} has no verified decider; the deletion is refused")
    self_approval = await review_kb_proposal(approval, session, _WHAT)
    selector, approved = _check_plan(approval)
    async with no_proposal_while(ACTION):  # one run at a time: two at once could each remove the copy the other keeps
        outcome, skipped = await _delete_judged(approval, self_approval, selector, approved)
    body = _report(outcome, skipped, self_approval)
    session.add(ApprovalComment(approval_id=approval.id, author="system", author_type="system", body=body))
    await session.commit()


async def _review(approval: "Approval", session: "AsyncSession") -> bool:
    return await review_kb_proposal(approval, session, _WHAT)


def register_maintenance_delete_action() -> None:
    """Idempotent: re-registering replaces the same key with an equal handler. Server-only, admin-only."""
    register_post_approval_action(
        ACTION,
        execute_maintenance_delete,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        review=_review,
    )
