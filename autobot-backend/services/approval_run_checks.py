# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether an action can still run, asked before the decision and when a request is read (#24664).

Every check reads only, and asks the action's own module, so it and the handler cannot disagree. It returns a
fixed code (translated by the client) or None. A check that raises claims nothing (``approval_action_facts``).
Imports are inside the functions: the action modules import the registry, which imports that table.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval
    from models.heartbeat import AgentRuntimeState


def _context(approval: "Approval") -> dict:
    return approval.context or {}


def under_named_pause(state: "AgentRuntimeState | None", context: dict) -> bool:
    """Whether the agent is still under the one pause a resume request names; a later pause has another id (#8734)."""
    from models.heartbeat import HeartbeatStatus

    return (
        state is not None
        and state.status == HeartbeatStatus.PAUSED.value
        and str(state.control_id) == context.get("control_id")
    )


async def agent_pause(approval: "Approval", session: "AsyncSession") -> str | None:
    from services.heartbeat_scheduler import _find_state

    context = _context(approval)
    state = await _find_state(session, str(context.get("agent_id") or ""))
    return None if under_named_pause(state, context) else "pause_ended"


async def chat_company(approval: "Approval", session: "AsyncSession") -> str | None:
    from chat_history import ChatHistoryManager
    from services import chat_company_assignment_action as action

    context = _context(approval)
    return await action.stale_code(ChatHistoryManager(), str(context["session_id"]), str(context["company_id"]))


async def chat_owner(approval: "Approval", session: "AsyncSession") -> str | None:
    from chat_history import ChatHistoryManager
    from services import chat_session_owner_action as action

    context = _context(approval)
    code = await action.account_block(session, str(context["owner"]), context.get("owner_id"))
    manager, session_id = ChatHistoryManager(), str(context["session_id"])
    if code := code or await action.session_block(manager, session_id):
        return code
    return "chat_has_owner" if await manager.get_session_owner(session_id) not in (None, "", context["owner"]) else None


async def empty_collection(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import chroma_empty_collections as action

    name = str(_context(approval)["collection"])
    if code := await action.name_block(name):
        return code
    code, _count = await action.collection_block(await action.get_async_chromadb_client(), name)
    return code


async def claude_md(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import claude_md_reindex_action as action
    from services.approval_execution import ActionRefused
    from services.kb_approved_delete import more_than_approved

    try:
        action._check_scope(approval)
    except ActionRefused:
        return "selector_changed"
    keys = await asyncio.to_thread(lambda: action.matching_chunk_keys(action.default_client(action.DATABASE)))
    return "more_than_approved" if more_than_approved(approval, len(keys), "chunks") else None


async def code_graph(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import code_graph_unscoped_cleanup as action

    return "wrong_collection" if _context(approval)["collection"] != action.collection_name() else None


async def credential_strip(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import connector_credential_scan as scan

    raw = await asyncio.to_thread(scan._read_raw, str(_context(approval)["connector_id"]))
    return scan.strip_target(raw)[2]


async def env_backup_copies(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import install_cleanup_actions as action

    return "other_installation" if action.other_installation(approval) else None


async def _collection_op(approval: "Approval", name: str) -> str | None:
    from services import kb_collection_delete_action as action

    return await action.delete_block(getattr(action, name), approval)


async def collection_delete(approval: "Approval", session: "AsyncSession") -> str | None:
    return await _collection_op(approval, "DELETE")


async def collection_bulk_delete(approval: "Approval", session: "AsyncSession") -> str | None:
    return await _collection_op(approval, "BULK_DELETE")


async def documents_delete(approval: "Approval", session: "AsyncSession") -> str | None:
    return await _collection_op(approval, "DOCUMENTS_DELETE")


async def kb_wipe(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import kb_wipe_action as action

    allowed = await asyncio.to_thread(action.kb_collection_names)
    try:
        action.plan_scope(approval, allowed)
    except ValueError:
        return "plan_invalid"
    return None


async def oauth_backup(approval: "Approval", session: "AsyncSession") -> str | None:
    from services.secrets_backup_verifier import backup_state

    reference = str(_context(approval).get("backup_reference") or "").strip()
    return "backup_unverifiable" if not reference or await backup_state(reference) is False else None


async def orphan_storage(approval: "Approval", session: "AsyncSession") -> str | None:
    """A membership question only: nothing is sized."""
    from services import orphan_storage as storage

    context = _context(approval)
    listed = await storage.is_candidate(context["provider"], context["candidate_id"])
    return "no_longer_orphaned" if listed is False else None


async def secret_duplicates(approval: "Approval", session: "AsyncSession") -> str | None:
    """The copies are unchanged; whether the survivor still works is probed only when the action runs."""
    from services import secret_duplicate_cleanup_action as action

    context = _context(approval)
    if not context.get("survivor_id"):
        return None
    return None if await action.copies_unchanged(session, context) else "copies_changed"


async def source_code_graph(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import source_code_graph_cleanup_action as action

    return "source_registered" if await action._source_exists(str(_context(approval)["source_id"])) else None


async def embedding_space(approval: "Approval", session: "AsyncSession") -> str | None:
    from services.knowledge import collection_space_stamp_action as action

    context = _context(approval)
    want = action.EmbeddingProvenance(str(context["model"]), int(context["dim"]))
    collection = await asyncio.to_thread(action._find_collection, str(context["collection"]))
    if collection is None:
        return "collection_gone"
    return "space_changed" if await asyncio.to_thread(action.space_block, collection, want) else None


async def transcriber_store(approval: "Approval", session: "AsyncSession") -> str | None:
    from services import transcriber_store_relocation_action as action

    return (await asyncio.to_thread(action.relocation_block, approval))[0]
