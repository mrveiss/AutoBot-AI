# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin routes under ``/api/settings``: stored copies of environment-supplied secrets (#23716, #17038).

    GET  /api/settings/env-secret-copies           file and key names -- read-only, never a value
    POST /api/settings/env-secret-copies/requests  PROPOSE removing them: a PENDING approval, nothing changed

Both routes answer which keys match, so each answer is audit-logged first (who and how many, never a value): a value
stored at a filled key is answered too, and that leaves a trace.

No route here removes anything. The removal runs from ``services.env_secret_copies_action`` after an admin
approves the proposal in the Approvals inbox; it is never auto-approved.
"""

import asyncio
import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_env_secret_copies import CopyRemovalRequestResponse, StoredCopiesResponse, StoredCopy
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_audit_actor_id
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log
from services.env_secret_copies import SCOPE_NOTE, EnvSecretCopy, find_copies
from services.env_secret_copies_action import (
    ACTION,
    RESOURCE,
    register_env_secret_copy_removal_action,
)
from services.kb_cleanup_proposals import (
    cleanup_proposal,
    create_proposal_once,
    find_pending_proposal,
    record_cleanup_proposed,
)

logger = get_logger(__name__)

_NOT_RECORDED = "The check could not be audit-logged, so it was not answered"
_OTHER_COPIES = "Another request proposed a different set of copies; check the list and ask again"

router = APIRouter(prefix="/env-secret-copies", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_env_secret_copy_removal_action()


def _context_copies(copies: List[EnvSecretCopy]) -> list:
    return [{"file": copy.file, "key": copy.key} for copy in copies]


async def _find_and_record(user: dict) -> List[EnvSecretCopy]:
    """The stored copies, handed out only once the durable row saying who asked is written (503 otherwise)."""
    actor = require_audit_actor_id(user)
    copies = await asyncio.to_thread(find_copies)
    try:
        written = await audit_log(
            AuditAction.ENV_COPY_REMOVAL_LISTED.value,
            result="success",
            user_id=actor,
            resource=RESOURCE,
            details={"count": len(copies)},
            durable=True,
        )
    except Exception:
        logger.exception("Stored secret copy check: the audit write raised")
        written = False
    if not written:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, _NOT_RECORDED)
    return copies


def _description(copies: List[EnvSecretCopy]) -> str:
    named = ", ".join(f"{copy.file}: {copy.key}" for copy in copies)
    return (
        f"{len(copies)} stored setting(s) hold the same value as a secret the environment supplies: {named}. "
        "Approving removes those keys and nothing else, each only if it still matches then. "
        f"{SCOPE_NOTE} Rotating the secret is a separate manual step."
    )


async def _create(
    service: ApprovalGateService, user: dict, copies: List[EnvSecretCopy], approval_id: uuid.UUID
) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    await record_cleanup_proposed(
        approval_id, user, operation=AuditAction.ENV_COPY_REMOVAL_PROPOSED.value, resource=RESOURCE
    )
    context = {
        "action": ACTION,
        "scope": RESOURCE,
        "copies": _context_copies(copies),
    }
    return await service.create_approval(
        **cleanup_proposal(
            user,
            title="Remove stored copies of environment-supplied secrets",
            description=_description(copies),
            context=context,
            approval_id=approval_id,
        )
    )


@router.get("", response_model=StoredCopiesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="list_env_secret_copies", error_code_prefix="SETTINGS"
)
async def list_env_secret_copies(current_user: dict = Depends(get_current_user)) -> StoredCopiesResponse:
    """Which stored settings duplicate an environment-supplied secret. Changes nothing but the audit log."""
    copies = await _find_and_record(current_user)
    return StoredCopiesResponse(copies=[StoredCopy(**entry) for entry in _context_copies(copies)], scope=SCOPE_NOTE)


async def _withdraw_if_outdated(service: ApprovalGateService, user: dict, copies: List[EnvSecretCopy]) -> None:
    """Withdraw an open proposal that names another set of copies; what a person reviews is never edited."""
    existing = await find_pending_proposal(service, ACTION, "scope", RESOURCE)
    if existing is not None and (existing.context or {}).get("copies") != _context_copies(copies):
        await service.withdraw(existing.id, by=require_audit_actor_id(user))


@router.post("/requests", response_model=CopyRemovalRequestResponse, status_code=status.HTTP_201_CREATED)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR, operation="propose_env_secret_copy_removal", error_code_prefix="SETTINGS"
)
async def propose_env_secret_copy_removal(
    current_user: dict = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> CopyRemovalRequestResponse:
    """Propose removal: a request, not a change. Reuses an open proposal for the same copies; 409 if none, or other."""
    copies = await _find_and_record(current_user)
    if not copies:
        raise HTTPException(status.HTTP_409_CONFLICT, "No stored setting duplicates an environment-supplied secret")
    service = ApprovalGateService(session)
    await _withdraw_if_outdated(service, current_user, copies)
    approval = await create_proposal_once(
        service,
        ACTION,
        "scope",
        RESOURCE,
        lambda approval_id: _create(service, current_user, copies, approval_id),
        current_user=current_user,
        resource=RESOURCE,
    )
    if (approval.context or {}).get("copies") != _context_copies(copies):  # a concurrent request won with others
        raise HTTPException(status.HTTP_409_CONFLICT, _OTHER_COPIES)
    return CopyRemovalRequestResponse(approval_id=str(approval.id), status=approval.status, action=ACTION)
