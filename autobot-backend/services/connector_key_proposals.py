# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes removing the private keys that connectors took in earlier; a person decides (#24170, #17038).

Connectors leave a source with a private key out (#24146), which says nothing about what is stored already. At
start-up this looks through the facts that came from a connector, with the same check, and raises one request for
those that hold a key. Only admins see the request. It names the sources, never the content, and an entry that not
everybody may read only as a private one. Nothing is removed before the request is approved, and what a person
refused is not proposed again. A refusal and every approved removal leave a durable audit entry.

An approved removal takes the fact with its embedding. The next sync does not bring the key back: it leaves the
source out, or stores it with the key masked (``knowledge.connectors.claim.leave_out_key_material``).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from autobot_shared.key_material import is_key_material, value_holds_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_url_credentials
from knowledge.ownership import VisibilityLevel
from knowledge.provenance import CONNECTOR, came_from_connector, connector_kind, is_from_connector
from knowledge_sync_replacement import record_fact_removal
from services.approval_execution import register_post_approval_action, verified_decider
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.kb_approved_delete import the_only_proposer
from services.kb_cleanup_proposals import (
    create_proposal_or_none,
    record_cleanup_outcome,
    record_cleanup_proposed,
    require_context,
    standing_contexts,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route to the executor below.
ACTION = "connector_key_material_removal"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "services.connector_key_proposals"
REQUESTED_BY = "service:connector-keys"
_SERVICE_USER = {"username": REQUESTED_BY, "role": "service", "service": True}
_RESOURCE = "knowledge_base"
#: One request lists at most this many; the rest are listed at the next start.
_MAX_LISTED = 200
_MAX_NAME = 200
_MAX_REASONS = 10
_PRIVATE = "a private entry"
#: Where the connectors keep the address or path a person knows the source by; ``source_id`` is often a digest.
_NAMED_BY = (
    "path",
    "url",
    "web_url",
    "jira_url",
    "confluence_url",
    "notion_page_url",
    "gitlab_issue_url",
    "gitlab_mr_url",
    "issue_url",
    "pr_url",
    "source_url",
    "file_path",
    "source_id",
)


def _source_name(metadata: dict[str, Any]) -> str:
    """Which source the fact came from, on one line; only that it is private when not everybody may read it."""
    if metadata.get("owner_id") or metadata.get("visibility") != VisibilityLevel.SYSTEM.value:
        return _PRIVATE
    names = (metadata[key] for key in _NAMED_BY if metadata.get(key))
    item = next((str(name) for name in names if not value_holds_key(name)), "")
    kind = connector_kind(metadata) or CONNECTOR
    return " ".join(f"{kind}: {redact_url_credentials(item)}".split())[:_MAX_NAME]


def _holds_a_key(fact: dict[str, Any]) -> bool:
    """In its text, or in the metadata a connector mapped from the source."""
    return is_key_material(fact["content"].encode("utf-8")) or value_holds_key(fact["metadata"])


def _with_keys(facts: list[dict[str, Any]]) -> dict[str, str]:
    return {fact["fact_id"]: _source_name(fact["metadata"]) for fact in facts if _holds_a_key(fact)}


async def find_connector_keys() -> dict[str, str]:
    """``{fact id: source name}`` of every stored fact that came from a connector and holds a private key."""
    from knowledge.fact_store import iter_facts
    from models.knowledge_fact import KnowledgeFact

    found: dict[str, str] = {}
    async for batch in iter_facts(where=(came_from_connector(KnowledgeFact.metadata_json),)):
        found |= await asyncio.to_thread(_with_keys, batch)
    return found


def _description(sources: dict[str, str]) -> str:
    lines = "\n".join(f"- {name} (entry {fact_id})" for fact_id, name in sources.items())
    return (
        "Connectors stored these entries in the knowledge base before they left private keys out. Each one holds a "
        "private key. Approving removes exactly these entries with their embeddings; the sources themselves are not "
        f"touched. A key that was stored here should also be replaced where it is used.\n\n{lines}"
    )


async def _raise_request(session: "AsyncSession", sources: dict[str, str]) -> str | None:
    """The durable audit row first (no row, no request), then the pending request it names; ``None`` without one."""
    from services.approval_gate_service import ApprovalGateService

    approval_id = uuid.uuid4()
    await record_cleanup_proposed(
        approval_id,
        _SERVICE_USER,
        operation=AuditAction.KNOWLEDGE_STORED_KEY_REMOVAL_PROPOSED.value,
        resource=_RESOURCE,
    )
    approval = await create_proposal_or_none(
        session,
        ApprovalGateService(session),
        requested_by=REQUESTED_BY,
        title=f"Remove {len(sources)} knowledge base entries that hold a private key",
        description=_description(sources),
        context={"action": ACTION, "fact_ids": list(sources), "sources": sources},
        approval_id=approval_id,
    )
    if approval is None:
        logger.error("The request %s to remove stored private keys was audited but not created", approval_id)
        return None
    return str(approval.id)


async def propose_key_removal() -> str | None:
    """Raise a request for the stored keys no request names yet; its id, or None when there are none."""
    found = await find_connector_keys()
    if not found:
        return None
    from user_management.database import get_async_session_factory

    async with get_async_session_factory()() as session:
        await the_only_proposer(session, ACTION)
        standing = await standing_contexts(session, REQUESTED_BY, ACTION)
        named = {fact_id for context in standing for fact_id in context.get("fact_ids", [])}
        fresh = [(fact_id, name) for fact_id, name in found.items() if fact_id not in named]
        if not fresh:
            return None
        gate_id = await _raise_request(session, dict(fresh[:_MAX_LISTED]))
    if gate_id is None:
        return None
    logger.warning(
        "Proposed the removal of private keys that connectors stored: %d of %d entries (approval %s)",
        min(len(fresh), _MAX_LISTED),
        len(fresh),
        gate_id,
    )
    return gate_id


async def _remove_one(kb: Any, fact_id: str, approval: "Approval", decider: uuid.UUID) -> str | None:
    """Remove one approved entry; ``None`` when it is gone, else why it stayed.

    A fact marked as important goes too: the person approved this very entry.
    """
    from knowledge.fact_store import load_fact  # the durable row, as the search for keys reads it

    fact = await load_fact(fact_id)
    if fact is None:
        return None
    if not is_from_connector(fact["metadata"]):
        return "no longer from a connector, kept"
    if not await asyncio.to_thread(_holds_a_key, fact):
        return "holds no private key any more, kept"
    details = {"approval_id": str(approval.id), "proposed_by": REQUESTED_BY, "reason": "holds a private key"}
    if not await record_fact_removal(fact_id, str(decider), details):
        return "audit entry not written, kept"
    result = await kb.delete_fact_if_unchanged(fact_id, fact)  # not one that replaced it since the check (#24293)
    if result.get("status") == "changed":
        return "changed after the check, kept"
    if result.get("status") == "error":
        logger.error("Entry %s holds a private key and could not be removed: %s", fact_id, result.get("message"))
        return "could not be removed"
    return None


async def execute_key_removal(approval: "Approval", session: "AsyncSession") -> None:
    """Remove exactly the entries an approved request named, one audit entry each, and record the outcome."""
    from knowledge_base import get_knowledge_base

    decider = verified_decider(approval)
    if not isinstance(decider, uuid.UUID):
        raise ValueError("the removal needs a verified human decider")
    (fact_ids,) = require_context(approval, "fact_ids")
    kb = await get_knowledge_base()
    stayed = []
    for fact_id in fact_ids:
        if reason := await _remove_one(kb, fact_id, approval, decider):
            stayed.append(f"{fact_id}: {reason}")
    removed = len(fact_ids) - len(stayed)
    await record_cleanup_outcome(
        approval,
        session,
        operation=AuditAction.KNOWLEDGE_STORED_KEY_REMOVAL.value,
        done=not stayed,
        resource=_RESOURCE,
        summary=f"Removal of stored private keys ({removed} of {len(fact_ids)} entries gone)",
        reason="; ".join(stayed[:_MAX_REASONS]) or None,
        partial=bool(removed and stayed),
    )


async def record_key_removal_refusal(approval: "Approval", _session: "AsyncSession") -> None:
    """The durable audit entry of a request that ended without a yes; the entries stay as they are."""
    details = {"approval_id": str(approval.id), "decision": approval.status}
    written = await audit_log(
        AuditAction.KNOWLEDGE_STORED_KEY_REMOVAL.value,
        result="denied",
        user_id=approval.decided_by_user,
        resource=_RESOURCE,
        details=details,
        durable=True,
    )
    if not written:
        raise RuntimeError(f"the audit entry for the refusal of approval {approval.id} was not written")


def register_key_removal() -> None:
    """Idempotent; ``api/approval_gates.py`` calls it. Server-only and admin-decided: it deletes stored knowledge."""
    register_post_approval_action(
        ACTION,
        execute_key_removal,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        on_declined=record_key_removal_refusal,
    )
