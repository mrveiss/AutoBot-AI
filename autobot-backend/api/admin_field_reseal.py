# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: re-seal field-sealed credentials after the secrets root key is rotated (#20744).

Endpoints (admin only):
    GET  /admin/field-seal/sites             the registered sites and whether the previous root key is set
    POST /admin/field-seal/reseal-requests   PROPOSE one bulk re-seal covering every registered site

The POST creates a PENDING approval and returns; it rewrites nothing, and no route or job approves it. The
re-seal runs only from the post-approval handler after an admin approves (#17038). It needs the key being
rotated away from in ``AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS``; without it no proposal is created.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_field_reseal import FieldResealResponse, FieldSiteListResponse, FieldSiteResponse
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.secrets_envelope import PREVIOUS_ROOT_KEY_ENV, load_previous_root_key
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.field_reseal_action import ACTION as FIELD_RESEAL
from services.field_reseal_action import RESOURCE, register_field_reseal
from services.field_reseal_sites import FIELD_SITES, resealable_names
from services.kb_cleanup_proposals import cleanup_proposal, create_proposal_once, record_cleanup_proposed

router = APIRouter(prefix="/admin/field-seal", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_field_reseal()

_SCOPE_KEY = "scope"
_SCOPE_ALL = "all"


def _previous_key_configured() -> bool:
    try:
        load_previous_root_key()
    except RuntimeError:
        return False
    return True


async def _create_proposal(service: ApprovalGateService, current_user: dict, approval_id: uuid.UUID) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    names = resealable_names()
    await record_cleanup_proposed(approval_id, current_user, operation="field_seal.reseal_proposed", resource=RESOURCE)
    return await service.create_approval(
        **cleanup_proposal(
            current_user,
            title=f"Re-seal {len(names)} stored credential sites under the new secrets root key",
            description=(
                f"After a root-key rotation these values no longer open: {', '.join(names)}. Approving re-seals "
                f"each under the current key, reading it with the key named in {PREVIOUS_ROOT_KEY_ENV}. A value "
                "that opens under neither key is left as it is and named in the outcome; no value is shown."
            ),
            context={"action": FIELD_RESEAL, _SCOPE_KEY: _SCOPE_ALL, "sites": names},
            approval_id=approval_id,
        )
    )


@router.get("/sites", response_model=FieldSiteListResponse)
async def list_field_sealed_sites() -> FieldSiteListResponse:
    """The registered stores of field-sealed values (names and locations, never values)."""
    return FieldSiteListResponse(
        previous_root_key_configured=_previous_key_configured(),
        sites=[
            FieldSiteResponse(
                name=s.name, store=s.store, location=s.location, resealable=s.resealable, reseal_note=s.reseal_note
            )
            for s in FIELD_SITES
        ],
    )


@router.post("/reseal-requests", response_model=FieldResealResponse, status_code=status.HTTP_201_CREATED)
async def propose_field_reseal(
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FieldResealResponse:
    """Propose re-sealing every registered site under the current root key: a request, not a rewrite.

    409 when the previous root key is not configured, because the handler could not read anything.
    """
    if not _previous_key_configured():
        raise HTTPException(status.HTTP_409_CONFLICT, f"{PREVIOUS_ROOT_KEY_ENV} is not set or not a valid key")
    service = ApprovalGateService(session)
    approval = await create_proposal_once(
        service,
        FIELD_RESEAL,
        _SCOPE_KEY,
        _SCOPE_ALL,
        lambda approval_id: _create_proposal(service, current_user, approval_id),
        current_user=current_user,
        resource=RESOURCE,
    )
    return FieldResealResponse(
        approval_id=str(approval.id), status=approval.status, action=FIELD_RESEAL, sites=resealable_names()
    )
