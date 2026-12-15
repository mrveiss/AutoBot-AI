# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC company-scoped secrets API routes (GH#8217).

Route group: /llc/secrets/{company_id}
  GET    /                   — list secret names and versions (no values)
  POST   /                   — set (create or update) a secret
  GET    /{name}             — get decrypted value for a named secret
  DELETE /{name}             — revoke a secret

Access control: the caller must present a valid authenticated session whose
tenant (`TenantContext.org_id`) matches the {company_id} path parameter
(GH#12147); platform admins are exempt. Listing names is open to any member of
the company; setting, reading a value and revoking need an owner or admin
membership of that company (``llc.services.authz.require_company_admin``),
since a plain member could otherwise read, overwrite or revoke every company
secret. Values are NEVER returned in list responses.
"""

import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from llc.deps import SESSION_DEP
from llc.models.secret import LLCSecret
from llc.services.authz import NotAuthorisedError, require_company_admin
from llc.services.secret import MasterKeyNotConfigured, SecretNotFound, SecretService
from user_management.services import TenantContext

from ._common import actor_id

logger = get_logger(__name__)

#: What the GUI shows when the deployment has no secrets master key (#23110).
MASTER_KEY_REFUSAL = "Company secrets are unavailable: this deployment has no secrets master key provisioned."

router = APIRouter(prefix="/secrets", tags=["llc-secrets"])


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class SecretSetRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    value: str = Field(..., min_length=1)


class SecretSummary(BaseModel):
    name: str
    version: int
    created_by_agent_id: str
    created_at: datetime
    updated_at: datetime
    revoked_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class SecretSetResponse(BaseModel):
    name: str
    version: int
    company_id: str


class SecretValueResponse(BaseModel):
    name: str
    version: int
    value: str


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------


def _get_service() -> SecretService:
    """The secrets service, or 503 with a stated reason when the deployment has no master key (#23110).

    A 500 from deep inside ``set`` told the operator nothing and the GUI nothing to show; the reason names no key,
    value or variable, only that the deployment must provision one.
    """
    service = SecretService()
    try:
        service.require_master_key()
    except MasterKeyNotConfigured:
        logger.error("Company secrets refused: the deployment has no secrets master key")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=MASTER_KEY_REFUSAL) from None
    return service


def _check_company_access(
    company_id: str,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> str:
    """Verify the authenticated caller belongs to the requested company (GH#12147).

    Tenant is derived server-side from the validated JWT/session
    (``require_org_context``), never from a client-supplied header. Returns
    the validated company_id. Raises HTTP 404 (not 403) on mismatch so a
    cross-tenant caller can't distinguish "not my company" from "doesn't
    exist" — matches the goals.py/companies.py idiom (GH#12136). Platform
    admins are exempt.
    """
    if str(company_id) != str(ctx.org_id) and not ctx.is_platform_admin:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found")
    return company_id


async def _require_secret_admin(
    company_id: str = Depends(_check_company_access),
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
    session: AsyncSession = SESSION_DEP,
) -> str:
    """Owner or admin of this company, or a platform admin; else 403.

    A tenant match alone let any member read, overwrite or revoke every company
    secret. The membership check is the company-wide gate (``require_company_admin``),
    with the actor taken from the session, never from the request.
    """
    if ctx.is_platform_admin:
        return company_id
    try:
        await require_company_admin(session, uuid.UUID(str(company_id)), actor_id(current_user))
    except NotAuthorisedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Company owner or admin required") from exc
    return company_id


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/{company_id}", response_model=List[SecretSummary])
async def list_secrets(
    company_id: str = Depends(_check_company_access),
    session: AsyncSession = SESSION_DEP,
    svc: SecretService = Depends(_get_service),
) -> List[SecretSummary]:
    """List secret names and versions.  Values are never included."""
    entries = await svc.list(session, company_id)
    return [SecretSummary(**e) for e in entries]


@router.post(
    "/{company_id}",
    response_model=SecretSetResponse,
    status_code=status.HTTP_201_CREATED,
)
async def set_secret(
    body: SecretSetRequest,
    company_id: str = Depends(_require_secret_admin),
    session: AsyncSession = SESSION_DEP,
    svc: SecretService = Depends(_get_service),
    current_user: dict = Depends(get_current_user),
) -> SecretSetResponse:
    """Create or update a secret.  Version increments on update."""
    secret = await svc.set(
        session=session,
        company_id=company_id,
        name=body.name,
        value=body.value,
        actor=str(actor_id(current_user)),
    )
    await session.commit()
    return SecretSetResponse(
        name=secret.name,
        version=secret.version,
        company_id=secret.company_id,
    )


@router.get("/{company_id}/{name}", response_model=SecretValueResponse)
async def get_secret(
    name: str,
    company_id: str = Depends(_require_secret_admin),
    session: AsyncSession = SESSION_DEP,
    svc: SecretService = Depends(_get_service),
) -> SecretValueResponse:
    """Return the decrypted plaintext value for a named secret."""
    try:
        plaintext = await svc.get(session=session, company_id=company_id, name=name)
    except SecretNotFound as exc:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from exc

    result = await session.execute(
        select(LLCSecret).where(
            LLCSecret.company_id == company_id,
            LLCSecret.name == name,
        )
    )
    row = result.scalar_one()
    return SecretValueResponse(name=row.name, version=row.version, value=plaintext)


@router.delete("/{company_id}/{name}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def revoke_secret(
    name: str,
    company_id: str = Depends(_require_secret_admin),
    session: AsyncSession = SESSION_DEP,
    svc: SecretService = Depends(_get_service),
    current_user: dict = Depends(get_current_user),
) -> None:
    """Revoke a secret.  The value becomes permanently inaccessible."""
    try:
        await svc.revoke(session=session, company_id=company_id, name=name, actor=str(actor_id(current_user)))
    except SecretNotFound as exc:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from exc
    await session.commit()
