# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is known about each post-approval action, next to the registry (#24661, #24664).

One row per registered action: whether approving it removes data, and either the check that runs before the
decision (``services.approval_run_checks``) or the reason none is needed.
``approval_action_facts_test.py`` holds the table equal to the registry, so a new action needs a row.
Proposals without an action are told apart by ``context["kind"]``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from services import approval_run_checks as checks

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: How long one check may take before it claims nothing.
CHECK_TIMEOUT_S = float(env("AUTOBOT_APPROVAL_RUN_CHECK_TIMEOUT_S"))

RunCheck = Callable[["Approval", "AsyncSession"], Awaitable["str | None"]]


@dataclass(frozen=True)
class ActionFacts:
    """``removes`` is a yes, a no, or a rule over the payload; exactly one of ``check`` and ``no_check`` is set."""

    removes: "bool | Callable[[dict], bool]"
    check: "RunCheck | None" = None
    no_check: str | None = None
    needs_session: bool = False


_PER_ITEM = "Each item is checked again when it runs; one that no longer qualifies is kept and named."
_NOTHING_LEFT = "With nothing left to act on it changes nothing and reports that."
_RECORDS_ONLY = "It records the decision only."
_ALWAYS_POSSIBLE = "Nothing that can change while it waits stops it."
_SETUP = "A missing key or setting can be put right while the request waits."
_CHECKED_THEN = "It checks again when it runs, and removes nothing when it no longer fits."
_COUNTED = "A refused removal is counted and proposed again; rejecting the request would end that."


def _has_survivor(context: dict) -> bool:
    return bool(context.get("survivor_id"))


ACTION_FACTS: dict[str, ActionFacts] = {
    "agent_automatic_pause_resume": ActionFacts(False, check=checks.agent_pause, needs_session=True),
    "ai_line.set_line": ActionFacts(False, no_check=_ALWAYS_POSSIBLE),
    "category_stale_ids_drop": ActionFacts(True, no_check=_PER_ITEM),
    "chat_company_assignment": ActionFacts(False, check=checks.chat_company),
    "chat_session_owner_assign": ActionFacts(False, check=checks.chat_owner, needs_session=True),
    "chroma_empty_collection_delete": ActionFacts(True, check=checks.empty_collection),
    "claude_md_reindex": ActionFacts(True, check=checks.claude_md),
    "code_graph_unscoped_delete": ActionFacts(True, check=checks.code_graph),
    "code_index_legacy_removal": ActionFacts(True, no_check=_CHECKED_THEN),
    "connector_credential_strip": ActionFacts(True, check=checks.credential_strip),
    "connector_key_material_removal": ActionFacts(True, no_check=_PER_ITEM),
    "connector_vault_import": ActionFacts(False, no_check=_SETUP),
    "conversation_file_cleanup": ActionFacts(True, no_check=_COUNTED),
    "conversation_file_gone_chat_cleanup": ActionFacts(True, no_check=_PER_ITEM),
    "conversation_file_quota_owner_assign": ActionFacts(False, no_check=_PER_ITEM),
    "env_backup_copies_cleanup": ActionFacts(True, check=checks.env_backup_copies),
    "env_secret_copy_removal": ActionFacts(True, no_check=_PER_ITEM),
    "field_seal_reseal": ActionFacts(False, no_check=_SETUP),
    "kb_collection_bulk_delete": ActionFacts(True, check=checks.collection_bulk_delete),
    "kb_collection_delete": ActionFacts(True, check=checks.collection_delete),
    "kb_documents_delete": ActionFacts(True, check=checks.documents_delete),
    "kb_sync_removal": ActionFacts(True, no_check=_PER_ITEM),
    "kb_wipe": ActionFacts(True, check=checks.kb_wipe),
    "legacy_transcript_delete": ActionFacts(True, no_check=_NOTHING_LEFT),
    "llc.code_source_removal_retry": ActionFacts(True, no_check=_NOTHING_LEFT),
    "llc.project_backfill": ActionFacts(False, no_check=_NOTHING_LEFT),
    "log_env_override_purge": ActionFacts(True, no_check=_NOTHING_LEFT),
    "mcp_tokens_rekey": ActionFacts(False, no_check=_PER_ITEM),
    "oauth_bundle_strip_app_credentials": ActionFacts(True, check=checks.oauth_backup),
    "org_subscription_tier_drop": ActionFacts(True, no_check=_NOTHING_LEFT),
    "orphan_storage_delete": ActionFacts(True, check=checks.orphan_storage),
    "provider_key_env_migration": ActionFacts(False, no_check=_PER_ITEM),
    "secret_duplicate_cleanup": ActionFacts(_has_survivor, check=checks.secret_duplicates, needs_session=True),
    "slm_backend_internal_key_realign": ActionFacts(False, no_check=_RECORDS_ONLY),
    "slm_node_ssh_password_delete": ActionFacts(True, no_check=_SETUP),
    "slm_node_stale_sync_files_cleanup": ActionFacts(True, no_check=_SETUP),
    "slm_secret_remote_copy_remove": ActionFacts(False, no_check=_RECORDS_ONLY),
    "slm_secret_vault_migrate": ActionFacts(False, no_check=_RECORDS_ONLY),
    "slm_sso_config_reseal": ActionFacts(False, no_check=_RECORDS_ONLY),
    "source_code_graph_cleanup": ActionFacts(True, check=checks.source_code_graph),
    "source_run_record_cleanup": ActionFacts(True, no_check=_NOTHING_LEFT),
    "stamp_collection_embedding_space": ActionFacts(False, check=checks.embedding_space),
    "transcriber_leftover_audio_remove": ActionFacts(True, no_check=_PER_ITEM),
    "transcriber_store_relocate": ActionFacts(False, check=checks.transcriber_store),
    "user_email_normalize_rewrite": ActionFacts(False, no_check=_PER_ITEM),
    "workflow_grant_subject_remap": ActionFacts(False, no_check=_PER_ITEM),
}

#: ``context["kind"]`` -> whether approving removes data, for a proposal that names no action.
KIND_REMOVES: dict[str, bool] = {
    "workspace_disposal": True,
    "attachment_orphan_files": False,
    "trigger_secret_plaintext_rewrite": False,  # nosec B105  # a kind of request, not a credential
}


def removes_data(context: "dict | None") -> bool | None:
    """Whether approving removes data; None when that is not known, which is never a no."""
    context = context or {}
    action, kind = context.get("action"), context.get("kind")
    if action is None:
        return KIND_REMOVES.get(kind) if isinstance(kind, str) else None
    facts = ACTION_FACTS.get(action) if isinstance(action, str) else None
    if facts is None:
        return None
    return facts.removes(context) if callable(facts.removes) else facts.removes


def _facts(approval: "Approval") -> "ActionFacts | None":
    action: Any = (approval.context or {}).get("action")
    return ACTION_FACTS.get(action) if isinstance(action, str) else None


async def _run(facts: "ActionFacts", approval: "Approval", session: "AsyncSession") -> str | None:
    if not facts.needs_session:
        return await facts.check(approval, session)
    async with session.begin_nested():  # a failed query ends this savepoint, not the decision's transaction
        return await facts.check(approval, session)


async def blocked_reason(approval: "Approval", session: "AsyncSession") -> str | None:
    """The code saying why *approval* can no longer be carried out, or None: it can, or that cannot be read."""
    facts = _facts(approval)
    if facts is None or facts.check is None:
        return None
    try:
        return await asyncio.wait_for(_run(facts, approval, session), CHECK_TIMEOUT_S)
    except Exception as exc:  # a time limit that ran out claims nothing either
        logger.warning("Approval %s: whether it can still run was not read: %s", approval.id, type(exc).__name__)
        return None
