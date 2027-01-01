# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SYSTEM-vault write paths of the Secrets Manager API (#17099, #17731).

`POST /api/secrets/` routes a SYSTEM-visibility secret to the envelope vault.
`PUT` and `DELETE /api/secrets/{id}` must reach the SAME destination, or the
vault copy serves a superseded value / outlives its own deletion. All three
operations live here so the destination is declared once, and every call goes
through `SecretsCoordinator`, whose `authorize()` grants SYSTEM-vault writes to
admins only -- there is no second credential path.

A refused write raises `SecretAccessError` (a `PermissionError`); the handlers
map it to 403 so the admin sees why, rather than a generic 500.
"""

import uuid
from collections.abc import Mapping
from typing import Dict

from fastapi import HTTPException
from sqlalchemy import select

from api.schemas_system import SecretCreateRequest, SecretUpdateRequest
from api.secrets_delete_outcome import error_for
from api.secrets_guarded_delete import guarded_delete
from autobot_shared.auth.internal_api_key import verify_internal_api_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.secrets_vault import VaultKind, VaultRef
from models.secret import Secret
from services.envelope_secrets_service import AmbiguousSecretError, SecretAccessError, SecretConflictError
from services.provider_key_generation import announce_change
from services.provider_key_vault import evict_hydrated_key, refresh_hydrated_key
from services.secret_names import ReservedSecretNameError

logger = get_logger(__name__)

_SYSTEM_VAULT = VaultRef(VaultKind.SYSTEM)


_METADATA_FIELDS = frozenset({"name", "description", "tags", "expires_at", "metadata"})


def _as_uuid(secret_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(secret_id)
    except ValueError:
        return None


async def _principal(owner_id: str) -> tuple[uuid.UUID, set[str]]:
    from user_management.middleware.rbac_middleware import rbac_middleware

    user_id = uuid.UUID(owner_id)
    return user_id, set(await rbac_middleware.get_user_permissions(user_id))


def _refuse_internal_key(headers: Mapping[str, str] | None, action: str) -> None:
    """An automatic actor never rotates or deletes a SYSTEM credential (#17038).

    The internal API key carries admin rights through `check_admin_permission`,
    and `SecretsCoordinator.authorize()` sees only the user id -- it cannot
    tell that the key was presented, so this is the one place that refuses it.
    A human admin's explicit call (no key) is unaffected.
    """
    if verify_internal_api_key((headers or {}).get("X-Internal-API-Key")):
        raise SecretAccessError(f"the internal API key may not {action} a system-vault secret")


def _coordinator_or_none():
    """The shared coordinator, or None when the vault is not configured (503)."""
    from api.envelope_secrets import get_coordinator

    try:
        return get_coordinator()
    except HTTPException as exc:
        if exc.status_code == 503:
            return None
        raise


async def _is_system_secret(session, secret_id: uuid.UUID) -> bool:
    row = await session.execute(
        select(Secret.owner_vault).where(Secret.id == secret_id, Secret.sealed_value.isnot(None))
    )
    owner = row.scalar_one_or_none()
    return owner is not None and VaultRef.parse(owner) == _SYSTEM_VAULT


def _summary(secret: Secret) -> Dict:
    return {
        "id": str(secret.id),
        "name": secret.name,
        "type": secret.type,
        "owner_vault": secret.owner_vault,
        "version": secret.version,
    }


async def create_system_vault_secret(request: SecretCreateRequest, owner_id: str) -> Dict:
    """Route a SYSTEM-visibility secret to EnvelopeSecretsService (#17099).

    Raises ValueError (-> 400) when `value` is missing, and SecretAccessError
    (-> 403) when the caller isn't an admin.
    """
    from api.envelope_secrets import get_coordinator
    from llc.deps import get_session

    if not request.value:
        raise ValueError("value is required for a system-visibility secret")
    user_id, permissions = await _principal(owner_id)
    coordinator = get_coordinator()
    async for session in get_session():
        try:
            secret = await coordinator.create(
                session,
                user_id=user_id,
                permissions=permissions,
                owner_vault=_SYSTEM_VAULT,
                name=request.name,
                secret_type=request.type.value,
                plaintext=request.value.encode("utf-8"),
            )
        except (AmbiguousSecretError, SecretConflictError, ReservedSecretNameError) as exc:
            raise error_for(exc) from None  # the fixed 409 (#17850); the route re-raises an HTTPException as is
        await session.commit()
        refresh_hydrated_key(secret.name, request.value)  # #22614: a saved provider key applies without a restart
        await announce_change()  # #24187: and in the other processes
        return {**_summary(secret), "already_existed": True} if secret.already_existed else _summary(secret)
    raise RuntimeError("get_session() yielded no session")  # pragma: no cover -- defensive, generator always yields


async def _unavailable_unless_not_system(vault_id: uuid.UUID) -> None:
    """With no coordinator, a SYSTEM secret is 503 (not 404); any other id stays 'not ours'."""
    from llc.deps import get_session

    async for session in get_session():
        if await _is_system_secret(session, vault_id):
            raise HTTPException(status_code=503, detail="envelope secrets store not configured")
        return


def _require_value_only(request: SecretUpdateRequest) -> None:
    """Refuse (ValueError -> 400) a rotate with no `value`, or with metadata that would be silently dropped."""
    if not request.value:
        raise ValueError("value is required to update a system-vault secret")
    if request.model_fields_set & _METADATA_FIELDS:
        raise ValueError("a system-vault secret has no editable metadata; send only the value")


async def rotate_system_vault_secret(
    secret_id: str, request: SecretUpdateRequest, owner_id: str, headers: Mapping[str, str] | None = None
) -> Dict | None:
    """Rotate a SYSTEM-vault secret's value; None when `secret_id` is not one.

    A SYSTEM secret has no metadata-only edit: an update without `value`, or with metadata
    that would be dropped, is refused (ValueError -> 400) rather than silently doing nothing.
    """
    from llc.deps import get_session

    value = request.value
    vault_id, coordinator = _as_uuid(secret_id), _coordinator_or_none()
    if vault_id is None:
        return None
    if coordinator is None:
        await _unavailable_unless_not_system(vault_id)
        return None
    async for session in get_session():
        if not await _is_system_secret(session, vault_id):
            return None
        _refuse_internal_key(headers, "rotate")
        user_id, permissions = await _principal(owner_id)
        _require_value_only(request)
        secret = await coordinator.rotate(
            session, user_id=user_id, permissions=permissions, secret_id=vault_id, new_plaintext=value.encode("utf-8")
        )
        await session.commit()
        refresh_hydrated_key(secret.name, value)  # #22614: a rotated provider key applies without a restart
        await announce_change()  # #24187: and in the other processes
        return _summary(secret)
    return None  # pragma: no cover -- defensive, generator always yields


async def system_vault_secret_name(secret_id: str) -> str | None:
    """The stored name of a SYSTEM-vault secret; None when *secret_id* is not one (#23047)."""
    from llc.deps import get_session

    vault_id = _as_uuid(secret_id)
    if vault_id is None or _coordinator_or_none() is None:
        return None
    async for session in get_session():
        if not await _is_system_secret(session, vault_id):
            return None
        return (await session.execute(select(Secret.name).where(Secret.id == vault_id))).scalar_one_or_none()
    return None  # pragma: no cover -- defensive, generator always yields


async def _guarded_vault_delete(
    coordinator, session, vault_id: uuid.UUID, owner_id: str, confirmed_digest: str | None
) -> None:
    """The main route's delete: the ONE guarded delete, with the manage-authority listing (`describe_dependencies`).

    The caller repeats the delete with the 409's `dependents_digest` once a human has seen the listing.
    """
    user_id, permissions = await _principal(owner_id)

    async def delete() -> None:
        await coordinator.delete(session, user_id=user_id, permissions=permissions, secret_id=vault_id)

    async def dependents() -> list:
        return await coordinator.describe_dependencies(
            session, user_id=user_id, permissions=permissions, secret_id=vault_id
        )

    await guarded_delete(session, vault_id, dependents=dependents, delete=delete, confirmed_digest=confirmed_digest)


async def delete_system_vault_secret(
    secret_id: str,
    owner_id: str,
    headers: Mapping[str, str] | None = None,
    confirmed_digest: str | None = None,
) -> bool:
    """Delete a SYSTEM-vault secret; False when `secret_id` is not one.

    Refused (409) while dependents exist unless `confirmed_digest` is the digest of the
    listed set (see `secrets_guarded_delete`). The internal API key is refused before any
    of this, so it cannot confirm.
    """
    from llc.deps import get_session

    vault_id, coordinator = _as_uuid(secret_id), _coordinator_or_none()
    if vault_id is None:
        return False
    if coordinator is None:
        await _unavailable_unless_not_system(vault_id)
        return False
    async for session in get_session():
        if not await _is_system_secret(session, vault_id):
            return False
        _refuse_internal_key(headers, "delete")
        name = (await session.execute(select(Secret.name).where(Secret.id == vault_id))).scalar_one_or_none()
        await _guarded_vault_delete(coordinator, session, vault_id, owner_id, confirmed_digest)
        await session.commit()
        if name:
            evict_hydrated_key(name)  # #22614: a deleted provider key stops resolving in this process
            await announce_change()
        return True
    return False  # pragma: no cover -- defensive, generator always yields


def _listing(secret: Secret) -> Dict:
    """Metadata only: no sealed value, DEK or plaintext ever leaves here."""
    return {**_summary(secret), "scope": "system", "visibility": "system", "has_value": True}


async def list_system_vault_secrets(owner_id: str) -> Dict | None:
    """Metadata (never values) of the SYSTEM-vault secrets, for an admin caller.

    Returns None for a non-admin, so their list response is unchanged. When the
    vault is unconfigured or unreadable the result says so
    (`available: False`) instead of silently omitting the vault part.
    """
    from llc.deps import get_session
    from services.secrets_principal_resolver import ADMIN_PERMISSION

    try:
        user_id, permissions = await _principal(owner_id)
    except ValueError:  # no UUID principal (unauthenticated/test identity): nothing vault-side to show
        return None
    if ADMIN_PERMISSION not in permissions:
        return None
    coordinator = _coordinator_or_none()
    if coordinator is None:
        return {"available": False, "secrets": []}
    try:
        async for session in get_session():
            listed = await coordinator.list(session, user_id=user_id, permissions=permissions)
            system = [_listing(s) for s in listed if VaultRef.parse(s.owner_vault) == _SYSTEM_VAULT]
            return {"available": True, "secrets": system}
    except Exception as exc:  # the legacy list must still return
        logger.warning("System vault listing unavailable: %s", type(exc).__name__)
    return {"available": False, "secrets": []}
