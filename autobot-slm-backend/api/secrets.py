# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
System Secrets API Routes (#1417)

Encrypted storage for internal system tokens (HF_TOKEN, API keys, etc.).
Admin-only — secrets are not exposed to end users.
"""

import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from autobot_shared.auth.permissions import Permission
from models.database import Node, SystemSecret
from models.schemas import (
    ApplySecretsRequest,
    ApplySecretsResponse,
    SecretCreate,
    SecretResponse,
    SecretUpdate,
)
from models.schemas_secrets import DependentRolesResponse
from services.ansible_secrets import _SECRET_TO_DEPENDENT_ROLES
from services.api_key_pepper import HMAC_PEPPER_KEY, invalidate_pepper_cache
from services.auth import require_permission
from services.database import get_db
from services.encryption import encrypt_data
from services.hf_token_validator import probe_hf_token
from services.system_secrets_vault import (
    delete_vault_copy,
    mirror_secret_to_vault,
    retrieve_secret,
)
from user_management.database import get_slm_db
from user_management.services.sso_secrets import SSOSecretsManager
from user_management.services.vault_client import VaultClientError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/secrets", tags=["secrets"])

HF_TOKEN_KEY = "hf_token"  # nosec B105  # secret-store key name, not a credential
HF_REJECTED_DETAIL = (
    "HuggingFace rejected this token (401): it appears invalid or revoked. "
    "Generate a new token at https://huggingface.co/settings/tokens and try again."
)


def _drop_pepper_cache_for(key: str) -> None:
    """A page write to the API-key pepper takes effect at once in this process (#19120)."""
    if key == HMAC_PEPPER_KEY:
        invalidate_pepper_cache()


async def _validate_if_hf_token(key: str, value: str) -> str | None:
    """Probe HF-token secrets at save time; raise 422 on a confirmed 401 (#11718).

    Returns a non-blocking warning string when HF could not be reached, so the
    caller can surface it without failing the save (offline installs).
    """
    if key != HF_TOKEN_KEY:
        return None
    is_valid, warning = await probe_hf_token(value)
    if is_valid is False:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=HF_REJECTED_DETAIL,
        )
    return warning


@router.get("", response_model=List[SecretResponse])
async def list_secrets(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> List[SecretResponse]:
    """List all system secrets (values never returned)."""
    result = await db.execute(select(SystemSecret).order_by(SystemSecret.key))
    return [SecretResponse.model_validate(s) for s in result.scalars().all()]


async def _write_sso_vault_first(db: AsyncSession, users_db: AsyncSession, key: str, value: str) -> None:
    """Write an ``sso:provider:`` key to the vault BEFORE the row commits (#22630).

    SSO reads the vault first, so a row committed ahead of a failed vault write
    would leave SSO serving the old secret. ``users_db`` is the user-management
    session (SSOProvider lives there); ``db`` is the control-plane session that
    owns SystemSecret. Order: vault write, commit the provider config on
    ``users_db``, then the caller commits ``db``. On a vault failure both
    sessions are rolled back and nothing is half-applied; no vault entry is
    deleted. If the later ``db`` commit fails, the vault and provider config
    already hold the new secret (the canonical copies) and only the legacy row
    is stale; repeating the request rotates idempotently.
    """
    try:
        if await SSOSecretsManager(users_db).store_from_secret_key(key, value):
            await users_db.commit()
    except VaultClientError as exc:
        await users_db.rollback()
        await db.rollback()
        logger.error("SSO vault write failed for %s: %s", key, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="vault write failed; nothing was changed",
        ) from exc


@router.post(
    "",
    response_model=SecretResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_secret(
    data: SecretCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    users_db: Annotated[AsyncSession, Depends(get_slm_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Create a new system secret (admin only)."""
    existing = await db.execute(select(SystemSecret).where(SystemSecret.key == data.key))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Secret '{data.key}' already exists",
        )

    warning = await _validate_if_hf_token(data.key, data.value)

    secret = SystemSecret(
        key=data.key,
        encrypted_value=encrypt_data(data.value),
        category=data.category,
        description=data.description,
    )
    db.add(secret)
    await _write_sso_vault_first(db, users_db, data.key, data.value)
    await db.commit()
    await db.refresh(secret)
    _drop_pepper_cache_for(data.key)

    # #14759: the delete path already maintained the vault copy; create did not,
    # so a migrated key edited later served its superseded value to vault readers.
    await mirror_secret_to_vault(data.key, data.value)

    logger.info("System secret created: %s [%s]", data.key, data.category)
    response = SecretResponse.model_validate(secret)
    response.warning = warning
    return response


@router.get("/dependent-roles", response_model=DependentRolesResponse)
async def get_dependent_roles_mapping(
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> DependentRolesResponse:
    """Return the secret-key -> dependent-role mapping for apply-secrets (#11719).

    Single source of truth is _SECRET_TO_DEPENDENT_ROLES in
    services/ansible_secrets.py; the frontend uses this to decide whether to
    show the "Apply to services" action for a given secret key.
    """
    return DependentRolesResponse(mapping=_SECRET_TO_DEPENDENT_ROLES)


@router.get("/{key}", response_model=SecretResponse)
async def get_secret(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Get a system secret metadata (value never returned)."""
    result = await db.execute(select(SystemSecret).where(SystemSecret.key == key))
    secret = result.scalar_one_or_none()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Secret not found",
        )
    return SecretResponse.model_validate(secret)


@router.get("/{key}/value")
async def get_secret_value(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> dict:
    """Get a decrypted secret value (admin only, for fleet provisioning).

    Legacy ``system_secrets`` first, unified System vault fallback (#10088
    Task 6a) — a key imported by the vault migration and later pruned from
    ``system_secrets`` stays reachable here.
    """
    value = await retrieve_secret(db, key)
    if value is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Secret not found",
        )
    return {"key": key, "value": value}


@router.put("/{key}", response_model=SecretResponse)
async def update_secret(
    key: str,
    data: SecretUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    users_db: Annotated[AsyncSession, Depends(get_slm_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Update a system secret (admin only)."""
    result = await db.execute(select(SystemSecret).where(SystemSecret.key == key))
    secret = result.scalar_one_or_none()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Secret not found",
        )

    warning = None
    if data.value is not None:
        warning = await _validate_if_hf_token(key, data.value)
        secret.encrypted_value = encrypt_data(data.value)
    if data.category is not None:
        secret.category = data.category
    if data.description is not None:
        secret.description = data.description
    if data.value is not None:
        await _write_sso_vault_first(db, users_db, key, data.value)

    await db.commit()
    await db.refresh(secret)
    _drop_pepper_cache_for(key)

    # Only when the value moved: a category/description edit leaves the stored
    # secret untouched, so re-writing the vault copy would be pure churn.
    if data.value is not None:
        await mirror_secret_to_vault(key, data.value)

    logger.info("System secret updated: %s", key)
    response = SecretResponse.model_validate(secret)
    response.warning = warning
    return response


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_secret(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> None:
    """Delete a system secret (admin only).

    Also deletes any imported vault copy (#10088 Task 6a) so a deleted
    secret can never resurrect through the vault-fallback read path.
    """
    result = await db.execute(select(SystemSecret).where(SystemSecret.key == key))
    secret = result.scalar_one_or_none()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Secret not found",
        )

    await db.delete(secret)
    await db.commit()
    _drop_pepper_cache_for(key)
    await delete_vault_copy(key)
    logger.info("System secret deleted: %s", key)


@router.post("/apply", response_model=ApplySecretsResponse)
async def apply_secret(
    payload: ApplySecretsRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> ApplySecretsResponse:
    """Propagate a stored secret to its dependent services (#11719).

    Re-renders only the env-file template(s) of the roles that consume this
    secret (see services.ansible_secrets._SECRET_TO_DEPENDENT_ROLES) and
    restarts the affected systemd service(s), limited to the nodes hosting
    those roles -- no full role redeploy required.
    """
    dependent_roles = _SECRET_TO_DEPENDENT_ROLES.get(payload.key)
    if not dependent_roles:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Secret '{payload.key}' has no lightweight apply mapping — "
                "use the role's Migrate/Redeploy action instead"
            ),
        )

    target_node_ids = await _find_node_ids_for_roles(db, dependent_roles)
    if not target_node_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No nodes are currently running roles that depend on " f"'{payload.key}': {', '.join(dependent_roles)}"
            ),
        )

    return await _run_apply_secrets(payload.key, dependent_roles, target_node_ids)


async def _find_node_ids_for_roles(db: AsyncSession, role_names: List[str]) -> List[str]:
    """Return node_ids whose Node.roles JSON column includes any of role_names (#11719).

    Filtering happens in Python (not a DB-side JSON-contains query) so this
    works identically across the SQLite and Postgres backends — same pattern
    as _get_active_role_names in api/roles.py.
    """
    result = await db.execute(select(Node.node_id, Node.roles))
    role_set = set(role_names)
    return [node_id for node_id, roles in result.all() if roles and role_set.intersection(roles)]


async def _run_apply_secrets(
    key: str,
    dependent_roles: List[str],
    target_node_ids: List[str],
) -> ApplySecretsResponse:
    """Execute the apply-secrets playbook limited to target nodes (#11719)."""
    from services.playbook_executor import PlaybookExecutor

    executor = PlaybookExecutor()
    logger.info(
        "Applying secret %s to roles %s on nodes %s",
        key,
        dependent_roles,
        target_node_ids,
    )
    result = await executor.execute_playbook(
        playbook_name="apply-secrets.yml",
        limit=target_node_ids,
        extra_vars={"apply_roles_csv": ",".join(dependent_roles)},
    )
    logger.info("Apply-secrets for %s: success=%s", key, result["success"])
    return ApplySecretsResponse(
        success=result["success"],
        key=key,
        dependent_roles=dependent_roles,
        target_node_ids=target_node_ids,
        output=result["output"],
        returncode=result["returncode"],
    )
