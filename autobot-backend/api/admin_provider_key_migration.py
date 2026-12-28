# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: move provider keys found in the environment into the secrets vault (#22614 AC4).

Endpoints (admin only):
    GET  /admin/provider-keys/env-keys          the key names still held only in the environment
    POST /admin/provider-keys/migration-requests PROPOSE moving them into the vault

The POST creates a PENDING approval and returns; it moves nothing, and no route or job approves it. The move
runs only from the post-approval handler after an admin approves (#17038). The environment values are never
removed by code; the approval's outcome tells the operator to remove them from the environment file.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_provider_key_migration import EnvKeysResponse, KeyMigrationResponse
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import cleanup_proposal, create_proposal_once, record_cleanup_proposed
from services.provider_key_migration_action import ACTION as KEY_MIGRATION
from services.provider_key_migration_action import (
    NAMES_KEY,
    RESOURCE,
    migratable_names,
    register_provider_key_migration,
)

router = APIRouter(prefix="/admin/provider-keys", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_provider_key_migration()

_SCOPE_KEY = "scope"
_SCOPE_ALL = "all"


async def _create_proposal(
    service: ApprovalGateService, current_user: dict, approval_id: uuid.UUID, names: list[str]
) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    await record_cleanup_proposed(
        approval_id, current_user, operation="provider_key.env_migration_proposed", resource=RESOURCE
    )
    return await service.create_approval(
        **cleanup_proposal(
            current_user,
            title=f"Move {len(names)} provider key(s) from the environment into the vault",
            description=(
                f"These keys are read from the environment: {', '.join(names)}. Approving stores each in the "
                "secrets vault (a name the vault already holds is left alone). The environment values are NOT "
                "removed: the outcome asks the operator to remove them from the environment file. No value is shown."
            ),
            context={"action": KEY_MIGRATION, _SCOPE_KEY: _SCOPE_ALL, NAMES_KEY: names},
            approval_id=approval_id,
        )
    )


@router.get("/env-keys", response_model=EnvKeysResponse)
async def list_env_held_keys(session: AsyncSession = Depends(get_db_session)) -> EnvKeysResponse:
    """The provider-key names a migration would move (names only, never values)."""
    return EnvKeysResponse(names=await migratable_names(session))


@router.post("/migration-requests", response_model=KeyMigrationResponse, status_code=status.HTTP_201_CREATED)
async def propose_provider_key_migration(
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> KeyMigrationResponse:
    """Propose moving every environment-held provider key into the vault: a request, not a move.

    409 when no key is held only in the environment.
    """
    names = await migratable_names(session)
    if not names:
        raise HTTPException(status.HTTP_409_CONFLICT, "no provider key is held only in the environment")
    service = ApprovalGateService(session)
    approval = await create_proposal_once(
        service,
        KEY_MIGRATION,
        _SCOPE_KEY,
        _SCOPE_ALL,
        lambda approval_id: _create_proposal(service, current_user, approval_id, names),
        current_user=current_user,
        resource=RESOURCE,
    )
    # The returned proposal may be an older pending one: report the names IT will migrate, not today's scan.
    return KeyMigrationResponse(
        approval_id=str(approval.id),
        status=approval.status,
        action=KEY_MIGRATION,
        names=list(approval.context[NAMES_KEY]),
    )
