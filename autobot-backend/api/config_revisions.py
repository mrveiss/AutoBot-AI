# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Config Revisions API (#1404)

Endpoints for listing, inspecting, and rolling back configuration revisions.
"""

import uuid
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_system import ConfigRevisionResponse
from api.settings_config import require_settings_admin
from api.user_management.dependencies import get_db_session
from autobot_shared.error_boundaries import ErrorCategory, PassThroughError, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams
from services.config_revision_service import ConfigRevisionService, redact_secrets
from services.config_rollback import UnsupportedRollbackTarget

logger = get_logger(__name__)
router = APIRouter()


# -- Helpers -----------------------------------------------------------


def _to_response(revision) -> ConfigRevisionResponse:
    """Convert a ConfigRevision ORM object to response schema (#1404).

    Masked again here: a row stored before #23909 still holds nested credentials.
    """
    return ConfigRevisionResponse(
        id=str(revision.id),
        entity_type=revision.entity_type,
        entity_id=revision.entity_id,
        before_config=redact_secrets(revision.before_config),
        after_config=redact_secrets(revision.after_config),
        changed_keys=revision.changed_keys or [],
        source=revision.source,
        created_by=revision.created_by,
        created_at=(revision.created_at.isoformat() if revision.created_at else None),
        updated_at=(revision.updated_at.isoformat() if revision.updated_at else None),
    )


# -- Endpoints ---------------------------------------------------------


@router.get(
    "/config-revisions/{entity_type}/{entity_id}",
    response_model=List[ConfigRevisionResponse],
    dependencies=[Depends(require_settings_admin)],  # as the settings routes (#23909)
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_revisions",
    error_code_prefix="CONFIG_REVISIONS",
)
async def list_revisions(
    entity_type: str,
    entity_id: str,
    pagination: PaginationParams = Depends(),
    session: AsyncSession = Depends(get_db_session),
):
    """List revision history for an entity, newest first (#1404)."""
    svc = ConfigRevisionService(session)
    revisions = await svc.get_revisions(
        entity_type=entity_type,
        entity_id=entity_id,
        limit=pagination.limit,
        offset=pagination.offset,
    )
    return [_to_response(r) for r in revisions]


@router.get(
    "/config-revisions/{entity_type}/{entity_id}/{revision_id}",
    response_model=ConfigRevisionResponse,
    dependencies=[Depends(require_settings_admin)],  # as the settings routes (#23909)
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_revision",
    error_code_prefix="CONFIG_REVISIONS",
)
async def get_revision(
    entity_type: str,
    entity_id: str,
    revision_id: uuid.UUID,
    session: AsyncSession = Depends(get_db_session),
):
    """Get a specific revision with diff metadata (#1404)."""
    svc = ConfigRevisionService(session)
    revision = await svc.get_revision(revision_id)
    if revision is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Revision {revision_id} not found",
        )
    if revision.entity_type != entity_type or revision.entity_id != entity_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Revision {revision_id} does not belong to {entity_type}/{entity_id}",
        )
    return _to_response(revision)


@router.post(
    "/config-revisions/{entity_type}/{entity_id}/{revision_id}/rollback",
    response_model=ConfigRevisionResponse,
    status_code=status.HTTP_201_CREATED,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="rollback_to_revision",
    error_code_prefix="CONFIG_REVISIONS",
)
async def rollback_to_revision(
    entity_type: str,
    entity_id: str,
    revision_id: uuid.UUID,
    actor: str = Depends(require_settings_admin),
    session: AsyncSession = Depends(get_db_session),
):
    """Roll back entity config to a prior revision (#1404).

    Applies the snapshot to the live config, then records a revision so the
    action is part of the audit trail (#18478). Unknown entities return 400.
    """
    svc = ConfigRevisionService(session)
    target = await svc.get_revision(revision_id)
    if target is not None and (target.entity_type, target.entity_id) != (entity_type, entity_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Revision {revision_id} does not belong to {entity_type}/{entity_id}",
        )
    try:
        new_revision = await svc.rollback_to_revision(revision_id, actor)
    except UnsupportedRollbackTarget as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except PassThroughError:
        raise  # a refused config write is a ValueError too, and not a 404 (#23738)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Request failed",
        )
    return _to_response(new_revision)
