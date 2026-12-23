# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
User Provider Credentials API (GH#9037)

Allows users to store their own API keys for LLM providers.
Credentials are stored with USER scope and used for per-run overrides.
"""

import json
from typing import Dict, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.secrets_audit import audit_secret_op
from api.user_management.dependencies import get_current_user_id, get_db_session
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import SecretType
from llm_shared.credential_redaction import redact_api_key
from models.secret import Secret, SecretScope
from services.secrets_service import SecretsService

logger = get_logger(__name__)

router = APIRouter(prefix="/user/provider-credentials", tags=["user-provider-credentials"])


class ProviderCredentialCreate(BaseModel):
    """Request to create/update user provider credential."""

    provider_name: str = Field(..., description="Provider name (anthropic, openai, etc)")
    api_key: str = Field(..., description="API key for the provider")
    base_url: str | None = Field(None, description="Optional base URL (for custom_openai, ollama)")
    additional_settings: Dict[str, str] | None = Field(None, description="Additional provider settings")


class ProviderCredentialResponse(BaseModel):
    """Response with provider credential info (redacted)."""

    id: UUID
    provider_name: str
    has_api_key: bool
    has_base_url: bool
    created_at: str
    updated_at: str


class ProviderCredentialsListResponse(BaseModel):
    """List of user's provider credentials."""

    credentials: List[ProviderCredentialResponse]


def _redact_api_key(api_key: str) -> str:
    """Redact API key for logging/display."""
    return redact_api_key(api_key)


def _encrypted_credential(request: ProviderCredentialCreate) -> str:
    """The credential JSON (api key, optional base URL and settings), encrypted for storage."""
    credential_data = {"api_key": request.api_key}
    if request.base_url:
        credential_data["base_url"] = request.base_url
    if request.additional_settings:
        credential_data.update(request.additional_settings)
    return SecretsService().cipher.encrypt(json.dumps(credential_data).encode()).decode()


async def _find_credential(db: AsyncSession, user_id: UUID, secret_name: str) -> Secret | None:
    """The user's active USER-scope credential row named *secret_name*, if any."""
    stmt = select(Secret).where(
        Secret.owner_id == user_id,
        Secret.name == secret_name,
        Secret.scope == SecretScope.USER.value,
        Secret.is_active == True,  # noqa: E712
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _upsert_credential(
    db: AsyncSession,
    user_id: UUID,
    request: ProviderCredentialCreate,
    secret_name: str,
    existing: Secret | None,
) -> tuple[Secret, bool]:
    """Write the credential row (replacing *existing* when given) and commit; returns ``(row, created)``."""
    encrypted_value = _encrypted_credential(request)
    if existing:
        existing.encrypted_value = encrypted_value
        existing.type = SecretType.API_KEY.value
        logger.info("Updated provider credential for user %s, provider %s", user_id, request.provider_name)
        await db.commit()
        return existing, False
    secret = Secret(
        owner_id=user_id,
        name=secret_name,
        type=SecretType.API_KEY.value,
        scope=SecretScope.USER.value,
        encrypted_value=encrypted_value,
        description=f"API credentials for {request.provider_name}",
    )
    db.add(secret)
    logger.info("Created provider credential for user %s, provider %s", user_id, request.provider_name)
    await db.commit()
    return secret, True


async def _record_attempt(operation: str, secret_id: str, http_request: Request, actor: str, secret_name: str) -> None:
    """The required intent record of a rotation or delete, written before the credential changes (#20557, #22992)."""
    await audit_secret_op(
        operation,
        secret_id,
        http_request,
        "attempted",
        required=True,
        actor=actor,
        phase="before_write",
        name=secret_name,
    )


async def _audited_upsert(
    db: AsyncSession, user_id: UUID, request: ProviderCredentialCreate, http_request: Request, secret_name: str
) -> tuple[Secret, bool]:
    """Upsert one credential with its audit trail (#22627).

    Replacing an existing credential is a rotation: its ``attempted`` record is written first and is
    required (503 when unwritable), so the old credential is never replaced without a durable record
    (#17038, #20557). A new credential has nothing to lose and is recorded best-effort once written.
    """
    actor = str(user_id)
    existing = await _find_credential(db, user_id, secret_name)
    existing_id = str(existing.id) if existing else ""  # scalar: a failed commit expires the row (#22641)
    if existing:
        await _record_attempt("UPDATE", existing_id, http_request, actor, secret_name)
    try:
        secret, created = await _upsert_credential(db, user_id, request, secret_name, existing)
    except Exception as exc:
        if existing:
            await audit_secret_op("UPDATE", existing_id, http_request, "failed", actor=actor, reason=type(exc).__name__)
        raise
    await _record_completed(db, secret, created, http_request, actor, secret_name)
    return secret, created


async def _record_completed(
    db: AsyncSession, secret: Secret, created: bool, http_request: Request, actor: str, secret_name: str
) -> None:
    """The committed write's outcome record, then (for a new row) the response refresh, which may fail."""
    await audit_secret_op(
        "CREATE" if created else "UPDATE",
        str(secret.id),
        http_request,
        actor=actor,
        phase="completed",
        name=secret_name,
    )
    if created:  # after the CREATE record: a failed refresh must not lose the committed row's event
        await db.refresh(secret)


async def _audited_delete(db: AsyncSession, secret: Secret, http_request: Request, actor: str, name: str) -> None:
    """Soft-delete one credential behind a required ``attempted`` record, so a failed delete leaves a trail (#22992)."""
    secret_id = str(secret.id)  # scalar: a failed commit expires the row (#22641)
    await _record_attempt("DELETE", secret_id, http_request, actor, name)
    try:
        secret.deactivate()
        await db.commit()
    except Exception as exc:
        await audit_secret_op("DELETE", secret_id, http_request, "failed", actor=actor, reason=type(exc).__name__)
        raise
    await audit_secret_op("DELETE", secret_id, http_request, actor=actor, phase="completed", name=name)


@router.post(
    "",
    response_model=ProviderCredentialResponse,
    status_code=status.HTTP_201_CREATED,
)
@with_error_handling(
    category=ErrorCategory.AUTHENTICATION,
    operation="create_user_provider_credential",
)
async def create_or_update_credential(
    request: ProviderCredentialCreate,
    http_request: Request,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db_session),
) -> ProviderCredentialResponse:
    """Create or update a user's provider credential.

    The credential is stored encrypted with USER scope, accessible only by
    the owner; an existing credential for the provider is updated. One audit event per write
    through the canonical emitter: name, actor and operation, never the value (#22627).
    """
    secret_name = f"provider_credential_{request.provider_name}"
    final_secret, created = await _audited_upsert(db, user_id, request, http_request, secret_name)
    return ProviderCredentialResponse(
        id=final_secret.id,
        provider_name=request.provider_name,
        has_api_key=True,
        has_base_url=request.base_url is not None,
        created_at=final_secret.created_at.isoformat() if hasattr(final_secret, "created_at") else "",
        updated_at=final_secret.updated_at.isoformat() if hasattr(final_secret, "updated_at") else "",
    )


@router.get(
    "",
    response_model=ProviderCredentialsListResponse,
)
@with_error_handling(
    category=ErrorCategory.AUTHENTICATION,
    operation="list_user_provider_credentials",
)
async def list_credentials(
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db_session),
) -> ProviderCredentialsListResponse:
    """List all provider credentials for the current user.

    Returns redacted credential info (no actual API keys).
    """
    stmt = select(Secret).where(
        Secret.owner_id == user_id,
        Secret.name.like("provider_credential_%"),
        Secret.scope == SecretScope.USER.value,
        Secret.is_active == True,  # noqa: E712
    )
    result = await db.execute(stmt)
    secrets = result.scalars().all()

    credentials = []
    for secret in secrets:
        # Extract provider name from secret name
        provider_name = secret.name.replace("provider_credential_", "")

        # Decrypt to check what settings are present
        secrets_service = SecretsService()
        try:
            decrypted = secrets_service.cipher.decrypt(secret.encrypted_value.encode()).decode()
            credential_data = json.loads(decrypted)
            has_base_url = "base_url" in credential_data
        except Exception:
            has_base_url = False

        credentials.append(
            ProviderCredentialResponse(
                id=secret.id,
                provider_name=provider_name,
                has_api_key=True,
                has_base_url=has_base_url,
                created_at=secret.created_at.isoformat() if hasattr(secret, "created_at") else "",
                updated_at=secret.updated_at.isoformat() if hasattr(secret, "updated_at") else "",
            )
        )

    return ProviderCredentialsListResponse(credentials=credentials)


@router.delete(
    "/{provider_name}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@with_error_handling(
    category=ErrorCategory.AUTHENTICATION,
    operation="delete_user_provider_credential",
)
async def delete_credential(
    provider_name: str,
    http_request: Request,
    user_id: UUID = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    """Delete a user's provider credential.

    Soft-delete by setting is_active = False, after the required ``attempted`` audit record (#22992).
    """
    secret_name = f"provider_credential_{provider_name}"
    secret = await _find_credential(db, user_id, secret_name)

    if not secret:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider credential for {provider_name} not found",
        )

    await _audited_delete(db, secret, http_request, str(user_id), secret_name)

    logger.info(
        "Deleted provider credential for user %s, provider %s",
        user_id,
        provider_name,
    )


__all__ = ["router"]
