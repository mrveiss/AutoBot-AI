# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SSO Provider Management API

Admin endpoints for managing SSO provider configurations.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.sso_deps import get_audit_db
from autobot_shared.audit_actions import spellings_of
from autobot_shared.auth.permissions import Permission
from autobot_shared.env_utils import env_int
from autobot_shared.http_refusal import fixed_refusal
from models.database import SlmNodeAuditLog
from services import slm_vault
from services.auth import require_permission
from services.slm_approval_client import ApprovalRefused
from services.sso_config_reseal import apply_sso_reseal, propose_sso_reseal
from services.step_up_auth import require_step_up
from user_management.database import get_slm_db
from user_management.schemas.sso import (
    SSOProviderCreate,
    SSOProviderHealthResponse,
    SSOProviderListResponse,
    SSOProviderResponse,
    SSOProviderUpdate,
    SSOResealProposalResponse,
    SSOResealResponse,
    SSOResealRunRequest,
    SSORotateKEKRequest,
    SSORotateValueRequest,
    SSORotationResponse,
    SSOTestResponse,
)
from user_management.services.base_service import TenantContext
from user_management.services.sso_service import (
    SSOProviderNotFoundError,
    SSOService,
    SSOServiceError,
)
from user_management.services.vault_client import VaultClientError

# Configurable look-back window for the health dashboard (no hard-coded literal).
SSO_HEALTH_WINDOW_DAYS = env_int("SSO_HEALTH_WINDOW_DAYS", 7)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/sso-providers", tags=["sso-providers"])


def _actor_id(current_user: dict) -> str | None:
    """The signed-in administrator's identity for the audit trail; ``None`` when the token names none.

    A login at this service names the administrator in ``sub`` only.
    """
    actor = current_user.get("user_id") or current_user.get("username") or current_user.get("sub")
    return str(actor) if actor else None


def _derive_health_status(
    success_count: int,
    failure_count: int,
    last_success_at: datetime | None,
    window_start: datetime,
) -> str:
    """Derive a health_status label from aggregated SSO login counts.

    Returns one of: healthy | warning | error | unknown.
    """
    if success_count == 0 and failure_count == 0:
        return "unknown"
    if failure_count > 0 and success_count == 0:
        return "error"
    if failure_count > 0 and last_success_at and last_success_at >= window_start:
        return "warning"
    return "healthy"


@router.get("", response_model=SSOProviderListResponse)
async def list_providers(
    org_id: uuid.UUID | None = None,
    active_only: bool = False,
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOProviderListResponse:
    """List SSO providers."""
    logger.info("Listing SSO providers (org_id=%s, active_only=%s)", org_id, active_only)
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    providers, total = await sso_service.list_providers(org_id=org_id, active_only=active_only)
    return SSOProviderListResponse(
        providers=[SSOProviderResponse.model_validate(p) for p in providers],
        total=total,
    )


@router.post("", response_model=SSOProviderResponse, status_code=status.HTTP_201_CREATED)
async def create_provider(
    provider_data: SSOProviderCreate,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOProviderResponse:
    """Create a new SSO provider."""
    logger.info(
        "Creating SSO provider: %s (%s)",
        provider_data.name,
        provider_data.provider_type,
    )
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    try:
        provider = await sso_service.create_provider(provider_data, actor=_actor_id(current_user))
        return SSOProviderResponse.model_validate(provider)
    except slm_vault.SlmVaultError as e:
        raise slm_vault.refusal_http(e) from e
    except Exception as e:
        logger.error("Failed to create SSO provider: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.get("/health", response_model=list[SSOProviderHealthResponse])
async def get_providers_health(
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
    audit_db: AsyncSession = Depends(get_audit_db),
) -> list[SSOProviderHealthResponse]:
    """Return per-provider health summary (failed-auth counts + last-success).

    Aggregates slm_node_audit_logs rows with category='sso', action='login' over the
    past SSO_HEALTH_WINDOW_DAYS days. Guarded by SECURITY_MANAGE permission.
    """
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)
    providers, _ = await sso_service.list_providers()

    window_start = datetime.now(timezone.utc) - timedelta(days=SSO_HEALTH_WINDOW_DAYS)

    # Single grouped aggregation over the window
    agg_result = await audit_db.execute(
        select(
            SlmNodeAuditLog.resource_id,
            func.count(SlmNodeAuditLog.id).filter(SlmNodeAuditLog.success.is_(True)).label("success_count"),
            func.count(SlmNodeAuditLog.id).filter(SlmNodeAuditLog.success.is_(False)).label("failure_count"),
            func.max(SlmNodeAuditLog.timestamp).filter(SlmNodeAuditLog.success.is_(True)).label("last_success_at"),
        )
        .where(SlmNodeAuditLog.category == "sso")
        .where(SlmNodeAuditLog.action.in_(sorted(spellings_of("auth.login"))))  # old rows say "login" (#18716)
        .where(SlmNodeAuditLog.timestamp >= window_start)
        .group_by(SlmNodeAuditLog.resource_id)
    )
    rows = {row.resource_id: row for row in agg_result.all()}

    from user_management.services.sso_rotation import check_staleness

    results: list[SSOProviderHealthResponse] = []
    for provider in providers:
        pid_str = str(provider.id)
        row = rows.get(pid_str)
        success_count = int(row.success_count) if row else 0
        failure_count = int(row.failure_count) if row else 0
        last_success_at = row.last_success_at if row else None
        health_status = _derive_health_status(success_count, failure_count, last_success_at, window_start)
        staleness = check_staleness(provider.id, provider.config)
        results.append(
            SSOProviderHealthResponse(
                provider_id=provider.id,
                name=provider.name,
                success_count=success_count,
                failure_count=failure_count,
                last_success_at=last_success_at,
                health_status=health_status,
                secret_staleness=staleness,
            )
        )

    return results


@router.get("/{provider_id}", response_model=SSOProviderResponse)
async def get_provider(
    provider_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOProviderResponse:
    """Get SSO provider by ID."""
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    try:
        provider = await sso_service.get_provider(provider_id)
        return SSOProviderResponse.model_validate(provider)
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e


@router.patch("/{provider_id}", response_model=SSOProviderResponse)
async def update_provider(
    provider_id: uuid.UUID,
    updates: SSOProviderUpdate,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOProviderResponse:
    """Update SSO provider."""
    logger.info("Updating SSO provider: %s", provider_id)
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    try:
        provider = await sso_service.update_provider(provider_id, updates, actor=_actor_id(current_user))
        return SSOProviderResponse.model_validate(provider)
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e
    except slm_vault.SlmVaultError as e:
        raise slm_vault.refusal_http(e) from e
    except Exception as e:
        logger.error("Failed to update SSO provider: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider_id: uuid.UUID,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> None:
    """Delete SSO provider."""
    logger.info("Deleting SSO provider: %s", provider_id)
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    try:
        await sso_service.delete_provider(provider_id, actor=_actor_id(current_user))
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e
    except slm_vault.SlmVaultError as e:
        raise slm_vault.refusal_http(e) from e
    except VaultClientError as e:  # an earlier main-backend copy could not be removed: the admin retries
        raise slm_vault.earlier_copy_refusal(e) from e


@router.get("/{provider_id}/test", response_model=SSOTestResponse)
async def test_provider(
    provider_id: uuid.UUID,
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOTestResponse:
    """Test SSO provider connection."""
    logger.info("Testing SSO provider: %s", provider_id)
    context = TenantContext(is_platform_admin=True)
    sso_service = SSOService(db, context)

    try:
        result = await sso_service.test_provider_connection(provider_id)
        return SSOTestResponse(**result)
    except SSOProviderNotFoundError as e:
        raise fixed_refusal(status.HTTP_404_NOT_FOUND) from e
    except SSOServiceError as e:
        logger.error("SSO provider test failed: %s", e)
        raise fixed_refusal(status.HTTP_400_BAD_REQUEST) from e


@router.get("/provider-templates/{provider_type}", response_model=dict)
async def get_provider_template(
    provider_type: str,
    domain: str = Query("", description="Domain or tenant ID for endpoint URL construction"),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
) -> dict:
    """Get pre-filled endpoint template for a known SSO provider type."""
    return SSOService.get_provider_endpoint_template(provider_type, domain)


# ---------------------------------------------------------------------------
# Secret rotation endpoints (#10154)
# ---------------------------------------------------------------------------


@router.post("/{provider_id}/rotate-kek", response_model=SSORotationResponse)
async def rotate_secret_kek(
    provider_id: uuid.UUID,
    body: SSORotateKEKRequest,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSORotationResponse:
    """Rotate the wrapping KEK for a provider secret (rewrap DEKs, plaintext unchanged).

    Use this for periodic key-hygiene cycles after rotating AUTOBOT_SECRETS_ROOT_KEY.
    """
    from user_management.services.sso_rotation import SSORotationError, rotate_kek

    logger.info("KEK rotation requested: provider=%s field=%s", provider_id, body.field)
    actor_id = _actor_id(current_user)
    try:
        result = await rotate_kek(
            db,
            provider_id=provider_id,
            field=body.field,
            new_root_key_b64=body.new_root_key,
            actor_id=actor_id,
        )
        await db.commit()
    except SSORotationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("KEK rotation failed: provider=%s field=%s: %s", provider_id, body.field, type(exc).__name__)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="rotation failed") from exc
    return SSORotationResponse(
        provider_id=provider_id,
        field=body.field,
        action=result["action"],
        vault_id=result["vault_id"],
        rotated_at=result["rotated_at"],
    )


_NOT_ACTIVE_DETAIL = "the rotation was recorded but the new value is not yet active; retry the rotation"
_ACTIVE_UNRECORDED_DETAIL = (
    "the new value was promoted but its completion could not be recorded, and a newer rotation may have replaced it; "
    "the credential works, retry the rotation to refresh the rotation status"
)


_SUPERSEDED_DETAIL = (
    "the submitted value was promoted, but a newer rotation request for this field superseded this one's status "
    "stamp and may have replaced the value; check the rotation status"
)


async def _promote_staged(provider_id: uuid.UUID, field: str, actor_id: str | None, staged: dict) -> str:
    """Promote the value this request staged; a refusal answers 503 with the old value still active."""
    from user_management.services.sso_rotation import promote_rotation

    try:
        return await promote_rotation(provider_id=provider_id, field=field, actor_id=actor_id, staged=staged["staged"])
    except Exception as exc:  # noqa: BLE001 -- the vault refused: nothing was activated, so the retry is safe
        logger.error("Value rotation committed but not promoted: provider=%s: %s", provider_id, type(exc).__name__)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_NOT_ACTIVE_DETAIL) from exc


async def _promote_committed_rotation(
    db: AsyncSession, provider_id: uuid.UUID, field: str, actor_id: str | None, staged: dict
) -> str:
    """Promote the value this request staged, then stamp the field rotated; a failure answers 503 (#23201).

    The rotated-at stamp is written only after the promotion landed, so health never reports a rotation that
    is not active. The vault commits on its own session, so once promotion succeeded a failed stamp does not undo
    it: that 503 says the value IS active and only the status is missing. A stamp that a newer request superseded
    (``record_promoted_rotation`` returns ``False``) answers 409: the health status is that request's, not this one's.
    """
    from user_management.services.sso_rotation import record_promoted_rotation

    vault_id = await _promote_staged(provider_id, field, actor_id, staged)
    try:
        recorded = await record_promoted_rotation(db, provider_id, field, staged["rotated_at"])
        await db.commit()
    except Exception as exc:  # noqa: BLE001 -- the value is active; only the status stamp failed
        await db.rollback()
        logger.error("Value rotation promoted but not recorded: provider=%s: %s", provider_id, type(exc).__name__)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_ACTIVE_UNRECORDED_DETAIL) from exc
    if not recorded:  # a newer staging or completion owns the stamp: answering 200 would report a status that is not
        logger.warning("Value rotation stamp superseded by a newer staging: provider=%s field=%s", provider_id, field)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_SUPERSEDED_DETAIL)
    return vault_id


async def _stage_value_rotation(
    db: AsyncSession, provider_id: uuid.UUID, body: SSORotateValueRequest, actor_id: str | None
) -> dict:
    """Stage the pending value and commit the provider update; any failure rolls back and leaves current unchanged."""
    from user_management.services.sso_rotation import SSORotationError, SSORotationUnavailable, rotate_value

    try:
        result = await rotate_value(
            db, provider_id=provider_id, field=body.field, new_value=body.new_value, actor_id=actor_id
        )
        await db.commit()
    except SSORotationUnavailable as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except SSORotationError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        await db.rollback()  # the provider save failed: the pending value is not promoted, the status is unchanged
        logger.error("Value rotation failed: provider=%s field=%s: %s", provider_id, body.field, type(exc).__name__)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="rotation failed") from exc
    return result


@router.post("/{provider_id}/rotate-value", response_model=SSORotationResponse)
async def rotate_secret_value(
    provider_id: uuid.UUID,
    body: SSORotateValueRequest,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSORotationResponse:
    """Re-seal a provider secret with a new plaintext value (operator-initiated rotation).

    Use this when the client secret has been rotated at the IdP.
    """
    logger.info("Value rotation requested: provider=%s field=%s", provider_id, body.field)
    actor_id = _actor_id(current_user)
    result = await _stage_value_rotation(db, provider_id, body, actor_id)
    result["vault_id"] = await _promote_committed_rotation(db, provider_id, body.field, actor_id, result)
    return SSORotationResponse(
        provider_id=provider_id,
        field=body.field,
        action=result["action"],
        vault_id=result["vault_id"],
        rotated_at=result["rotated_at"],
    )


# --- Re-sealing provider config after a root-key rotation, only through a human approval (#20744, #17038) ---


def _reseal_recorder(actor_id: str | None, approval_id: uuid.UUID):
    """One ``slm_node_audit_logs`` row per field the re-seal touches, committed on its own session; never a value."""

    async def record(provider_id: uuid.UUID, field: str, state: str) -> None:
        from api.security import create_audit_log
        from services.database import db_service

        async with db_service.session() as audit_db:
            await create_audit_log(
                audit_db,
                category="security",
                action="sso.config_reseal",
                user_id=actor_id,
                resource_type="sso_provider",
                resource_id=str(provider_id),
                description=f"SSO provider config re-seal {state} for field {field or '(whole row)'}",
                success=state != "failed",
                extra_data={"field": field, "state": state, "approval_id": str(approval_id)},
            )

    return record


@router.post("/config-reseal/proposals", response_model=SSOResealProposalResponse)
async def propose_provider_config_reseal(
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
) -> SSOResealProposalResponse:
    """Propose re-sealing every provider's stored credentials; a human decides it in the Approvals inbox."""
    logger.info("SSO config re-seal proposal requested by %s", _actor_id(current_user))
    try:
        return SSOResealProposalResponse(**await propose_sso_reseal())
    except ApprovalRefused as refusal:
        raise HTTPException(refusal.status_code, refusal.reason) from refusal


@router.post("/config-reseal/run", response_model=SSOResealResponse)
async def run_provider_config_reseal(
    body: SSOResealRunRequest,
    _step_up: dict = Depends(require_step_up),
    current_user: dict = Depends(require_permission(Permission.SECURITY_MANAGE)),
    db: AsyncSession = Depends(get_slm_db),
) -> SSOResealResponse:
    """Re-seal under the approval a human gave; values that could not be re-sealed are named and left as they are."""
    actor_id = _actor_id(current_user)
    logger.info("SSO config re-seal run requested by %s", actor_id)
    try:
        outcome = await apply_sso_reseal(db, body.approval_id, _reseal_recorder(actor_id, body.approval_id))
    except ApprovalRefused as refusal:
        logger.warning("SSO config re-seal refused: %s", refusal.reason)
        raise HTTPException(refusal.status_code, refusal.reason) from refusal
    return SSOResealResponse(
        resealed=outcome.resealed,
        unchanged=outcome.unchanged,
        unrecorded=outcome.unrecorded,
        failed=outcome.failed,
    )
