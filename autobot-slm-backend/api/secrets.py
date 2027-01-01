# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
System Secrets API Routes (#1417)

Encrypted storage for internal system tokens (HF_TOKEN, API keys, etc.) in the SLM's own vault
(``services.slm_vault``, #22630); legacy ``system_secrets`` rows are read until migrated.
Admin-only — secrets are not exposed to end users.
"""

import logging
import uuid
from datetime import datetime
from typing import Any, List, NamedTuple

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from autobot_shared.auth.permissions import Permission
from autobot_shared.http_refusal import refusal_text
from autobot_shared.llm_provider_key_names import LLM_PROVIDER_KEY_NAMES
from autobot_shared.security.redaction import safe_log_text
from models.database import Node, SystemSecret
from models.schemas import (
    ApplySecretsRequest,
    ApplySecretsResponse,
    SecretCreate,
    SecretResponse,
    SecretUpdate,
)
from models.schemas_secrets import DependentRolesResponse, ProviderKeyState, ProviderKeyStatusResponse
from services import slm_vault
from services.ansible_secrets import _DEPENDENT_ROLES_BY_KEY
from services.api_key_pepper import HMAC_PEPPER_KEY, invalidate_pepper_cache
from services.auth import require_permission
from services.database import get_db
from services.hf_token_validator import probe_hf_token
from services.slm_approval_client import ApprovalRefused
from services.slm_secret_migration import apply_migration, propose_migration
from services.system_secrets_vault import (
    IRREDUCIBLE_KEYS,
    SECRET_TYPE,
    delete_vault_copy,
    propose_remote_copy_removal,
    record_backend_copy_tombstone,
    retrieve_secret,
)
from user_management.services import vault_client
from user_management.services.vault_client import VaultClientError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/secrets", tags=["secrets"])

HF_TOKEN_KEY = "hf_token"  # nosec B105  # secret-store key name, not a credential
HF_REJECTED_DETAIL = (
    "HuggingFace rejected this token (401): it appears invalid or revoked. "
    "Generate a new token at https://huggingface.co/settings/tokens and try again."
)


def _refused(status_code: int, code: str, names: list[str], roles: list[str] | None = None) -> HTTPException:
    """The refusal of a secret request: *code* and the fixed text for *status_code* (#21900, #21734).

    The Secrets page words each *code* itself. The key and role names go to the log only.
    """
    logger.warning(
        "Secret request refused with %s: %s (%d keys: %s; roles: %s)",
        status_code,
        code,
        len(names),
        ", ".join(safe_log_text(name) for name in names),  # each on its own: the helper cuts a long text
        safe_log_text(", ".join(roles or [])),
    )
    return HTTPException(status_code, detail={"code": code, "message": refusal_text(status_code)})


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


class _Entry(NamedTuple):
    """One secret's metadata, from either store; never a value."""

    key: str
    category: str
    description: str | None
    created_at: datetime | None
    updated_at: datetime | None
    row_id: int


def _entry_of(row: Any, key: str) -> _Entry:
    """The metadata of a vault entry or a legacy row (both carry the same columns)."""
    return _Entry(key, row.category, row.description, row.created_at, row.updated_at, row.id)


def _response(entry: _Entry, row_id: int | None = None, warning: str | None = None) -> SecretResponse:
    return SecretResponse(
        id=entry.row_id if row_id is None else row_id,
        key=entry.key,
        category=entry.category,
        description=entry.description,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
        warning=warning,
    )


async def _legacy_row(db: AsyncSession, key: str) -> SystemSecret | None:
    return (await db.execute(select(SystemSecret).where(SystemSecret.key == key))).scalar_one_or_none()


async def _entry_for(db: AsyncSession, key: str) -> _Entry | None:
    """The key's metadata: the SLM vault's entry, else a not-yet-migrated legacy row."""
    try:
        vault_row = await slm_vault.get_entry(db, key)
    except (
        slm_vault.SlmVaultError
    ) as exc:  # a reserved name (422) or an unreachable vault (503), never an unhandled 500
        raise slm_vault.refusal_http(exc) from exc
    if vault_row is not None:
        return _entry_of(vault_row, key)
    legacy = await _legacy_row(db, key)
    return None if legacy is None else _entry_of(legacy, key)


def _actor_of(user: dict) -> str:
    return str(user.get("sub") or slm_vault.SERVICE_ACTOR)


@router.get("", response_model=List[SecretResponse])
async def list_secrets(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> List[SecretResponse]:
    """List all system secrets (values never returned): the SLM vault's, then those not yet migrated.

    A key in both stores is listed once, as the vault's. ``id`` is opaque and unique within one listing;
    every route addresses a secret by its key.
    """
    entries = {r.name: _entry_of(r, r.name) for r in await slm_vault.list_secrets(db)}
    legacy = await db.execute(select(SystemSecret).order_by(SystemSecret.key))
    for row in legacy.scalars().all():
        entries.setdefault(row.key, _entry_of(row, row.key))
    return [_response(e, row_id=i) for i, e in enumerate(sorted(entries.values(), key=lambda e: e.key), start=1)]


@router.post(
    "",
    response_model=SecretResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_secret(
    data: SecretCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Create a new system secret in the SLM vault (admin only)."""
    _refuse_bootstrap_key(data.key)
    if await _entry_for(db, data.key) is not None:
        raise _refused(status.HTTP_409_CONFLICT, "secret_exists", [data.key])
    warning = await _validate_if_hf_token(data.key, data.value)
    await _store(db, data.key, data.value, _actor_of(user), data.category, data.description, create_only=True)
    _drop_pepper_cache_for(data.key)
    logger.info("System secret created [%s]", safe_log_text(data.category))
    return _response(await _require_entry(db, data.key), warning=warning)


def _refuse_bootstrap_key(key: str) -> None:
    """The auth-bootstrap key is read from its legacy row only, so a vault-only write would never be served."""
    if key in IRREDUCIBLE_KEYS:
        raise _refused(status.HTTP_409_CONFLICT, "secret_set_in_configuration", [key])


async def _store(
    db: AsyncSession,
    key: str,
    value: str,
    actor: str,
    category: str | None,
    description: str | None,
    *,
    create_only: bool = False,
) -> None:
    """Write *value* to the SLM vault and commit; the vault is the only place a write lands (#22630).

    *create_only* (a create) never replaces an entry a concurrent create wrote after the caller's check: 409.
    An update that loses to a concurrent write is a 409 with its own code: the caller saves again.
    """
    fields = {"category": category, "description": description, "create_only": create_only}
    try:
        await slm_vault.set_secret(db, key, value, secret_type=SECRET_TYPE, actor=actor, **fields)
    except (slm_vault.SlmVaultEntryExists, slm_vault.SlmVaultConflict) as exc:  # a concurrent write won
        await db.rollback()
        code = "secret_exists" if create_only else "secret_changed_meanwhile"
        raise _refused(status.HTTP_409_CONFLICT, code, [key]) from exc
    except slm_vault.SlmVaultError as exc:
        await db.rollback()
        raise slm_vault.refusal_http(exc) from exc
    await db.commit()


async def _require_entry(db: AsyncSession, key: str) -> _Entry:
    entry = await _entry_for(db, key)
    if entry is None:
        raise _refused(status.HTTP_404_NOT_FOUND, "secret_not_found", [key])
    return entry


# --- Moving legacy secrets into the SLM vault, only through ONE human approval (#22630, #17038) ---
class MigrationKeys(BaseModel):
    """The keys to move (system and ``sso:provider:*`` keys); the proposal and the run name them, never a value."""

    keys: List[str] = Field(..., min_length=1)  # the backend queue and apply_migration cap and check each name


class MigrationRun(MigrationKeys):
    """The keys to move and the approval a human gave for exactly that set."""

    approval_id: uuid.UUID


class MigrationProposal(BaseModel):
    """The open approval for the keys' move, and whether this call created it."""

    approval_id: str
    status: str
    created: bool


class MigrationResult(BaseModel):
    """What the migration did: the keys copied, and those skipped (already in the vault, or no legacy row)."""

    copied: List[str]
    skipped: List[str]


class RotationKey(BaseModel):
    """The new root key of the rotation to abort or finish: it proves which rotation, and is never echoed.

    No ``max_length``: a validation error would echo the input; ``_new_kek`` rejects a bad key with a fixed message.
    """

    new_root_key: str = Field(min_length=1, repr=False)


async def _rotation_step(step: Any, body: RotationKey, db: AsyncSession, user: dict) -> None:
    """Run an audited rotation step and commit; 409 when entries block it (the log names them), 404 when none runs."""
    try:
        done = await step(db, body.new_root_key, actor=_actor_of(user))
        await db.commit()
    except (slm_vault.SlmVaultRotationNotAbortable, slm_vault.SlmVaultRotationNotFinishable) as exc:
        await db.rollback()
        aborting = isinstance(exc, slm_vault.SlmVaultRotationNotAbortable)
        code = "rotation_not_abortable" if aborting else "rotation_not_finishable"
        raise _refused(status.HTTP_409_CONFLICT, code, exc.names) from exc
    except slm_vault.SlmVaultError as exc:
        await db.rollback()
        raise slm_vault.refusal_http(exc) from exc
    if not done:
        raise _refused(status.HTTP_404_NOT_FOUND, "no_rotation", [])


@router.post("/vault/rotation/abort")
async def abort_vault_rotation(
    body: RotationKey,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> dict[str, bool]:
    """Lift the write block of a root-key rotation abandoned before any entry moved (admin only, audited).

    409 when an entry is already sealed under the new key (the log names them): finish the rotation instead.
    """
    await _rotation_step(slm_vault.rotation().abort_rotation, body, db, user)
    return {"aborted": True}


@router.post("/vault/rotation/finish")
async def finish_vault_rotation(
    body: RotationKey,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> dict[str, bool]:
    """End a completed root-key rotation once every worker runs the new key: removes the write block (audited)."""
    await _rotation_step(slm_vault.rotation().finish_rotation, body, db, user)
    return {"finished": True}


@router.post("/migration/proposals", response_model=MigrationProposal)
async def propose_secret_migration(
    body: MigrationKeys,
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> MigrationProposal:
    """Propose moving keys into the SLM vault in one approval; a human decides it in the Approvals inbox."""
    try:
        return MigrationProposal(**await propose_migration(body.keys))
    except ApprovalRefused as refusal:
        raise HTTPException(refusal.status_code, refusal.reason) from refusal


@router.post("/migration/run", response_model=MigrationResult)
async def run_secret_migration(
    body: MigrationRun,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> MigrationResult:
    """Move the keys into the SLM vault under the approval a human gave; the legacy rows are kept."""
    try:
        result = await apply_migration(db, body.keys, body.approval_id, _actor_of(user))
    except ApprovalRefused as refusal:
        logger.warning("Migration of system secrets refused: %s", refusal.reason)
        raise HTTPException(refusal.status_code, refusal.reason) from refusal
    return MigrationResult(**result)


@router.get("/dependent-roles", response_model=DependentRolesResponse)
async def get_dependent_roles_mapping(
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> DependentRolesResponse:
    """Return the secret-key -> dependent-role mapping for apply-secrets (#11719).

    Single source of truth is _DEPENDENT_ROLES_BY_KEY in
    services/ansible_secrets.py; the frontend uses this to decide whether to
    show the "Apply to services" action for a given secret key.
    """
    return DependentRolesResponse(mapping=_DEPENDENT_ROLES_BY_KEY)


@router.get("/provider-keys/status", response_model=ProviderKeyStatusResponse)
async def get_provider_key_status(
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> ProviderKeyStatusResponse:
    """Which provider keys the main backend's System vault holds: names and yes/no, never a value (#17813).

    A vault that cannot be listed is ``vault_readable=False`` with no keys, never a list of absent ones.
    """
    try:
        held = {entry.get("name") for entry in await vault_client.vault_list()}
    except (VaultClientError, aiohttp.ClientError, TimeoutError) as exc:
        logger.warning("Provider key status: the System vault could not be listed (%s)", type(exc).__name__)
        return ProviderKeyStatusResponse(vault_readable=False, keys=[])
    keys = [ProviderKeyState(name=name, stored=name in held) for name in sorted(LLM_PROVIDER_KEY_NAMES)]
    return ProviderKeyStatusResponse(vault_readable=True, keys=keys)


@router.get("/{key}", response_model=SecretResponse)
async def get_secret(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Get a system secret metadata (value never returned)."""
    return _response(await _require_entry(db, key))


@router.get("/{key}/value")
async def get_secret_value(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> dict:
    """Get a decrypted secret value (admin only, for fleet provisioning).

    The SLM vault first, then the legacy ``system_secrets`` row and any earlier main-backend copy
    until the key is migrated (#22630); resolved on each call, so a rotation is served at once.
    """
    try:
        value = await retrieve_secret(db, key)
    except slm_vault.SlmVaultError as exc:  # the vault holds the key but cannot open it: never serve an older copy
        raise slm_vault.refusal_http(exc) from exc
    if value is None:
        raise _refused(status.HTTP_404_NOT_FOUND, "secret_not_found", [key])
    return {"key": key, "value": value}


@router.put("/{key}", response_model=SecretResponse)
async def update_secret(
    key: str,
    data: SecretUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> SecretResponse:
    """Update a system secret (admin only); a new value is written to the SLM vault, never to the legacy row."""
    entry = await _require_entry(db, key)
    warning = None
    if data.value is not None:
        _refuse_bootstrap_key(key)
        warning = await _validate_if_hf_token(key, data.value)
        description = entry.description if data.description is None else data.description
        await _store(db, key, data.value, _actor_of(user), data.category or entry.category, description)
        _drop_pepper_cache_for(key)
    else:
        await _update_metadata(db, key, data)
    logger.info("System secret updated")
    return _response(await _require_entry(db, key), warning=warning)


async def _update_metadata(db: AsyncSession, key: str, data: SecretUpdate) -> None:
    """A category or description edit: the vault entry's, or a not-yet-migrated legacy row's."""
    if await slm_vault.update_metadata(db, key, category=data.category, description=data.description) is None:
        legacy = await _legacy_row(db, key)
        if legacy is None:  # deleted between the route's lookup and this write
            await db.rollback()
            raise _refused(status.HTTP_404_NOT_FOUND, "secret_not_found", [key])
        legacy.category = data.category or legacy.category
        legacy.description = data.description if data.description is not None else legacy.description
    await db.commit()


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_secret(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> None:
    """Delete a system secret (admin only): the vault entry, and the legacy row and earlier copy if any.

    This is the admin's own request, so the legacy row goes with it: a deleted secret must not
    resurrect through the legacy fallback read.
    """
    await _require_entry(db, key)
    try:
        in_vault = await slm_vault.delete_secret(db, key, actor=_actor_of(user))
    except slm_vault.SlmVaultError as exc:
        await db.rollback()
        raise slm_vault.refusal_http(exc) from exc
    await _delete_legacy_row(db, key, _actor_of(user), audited=in_vault)
    await _drop_earlier_copy(db, key, _actor_of(user))
    await db.commit()
    _drop_pepper_cache_for(key)
    logger.info("System secret deleted")


async def _drop_earlier_copy(db: AsyncSession, key: str, actor: str) -> None:
    """Remove the main backend's earlier copy before the delete commits; one that stays readable fails the delete.

    A retry then finishes the removal, so the deleted secret cannot resurrect through the fallback read. Without
    backend credentials the copy cannot even be looked for: the delete still goes ahead (a standalone SLM could
    never delete otherwise), but a possible remote copy is proposed to a human and audited (#23199, #17038).
    """
    try:
        unchecked = await delete_vault_copy(key)
    except VaultClientError as exc:
        await db.rollback()
        raise slm_vault.earlier_copy_refusal(exc) from exc
    if unchecked is True:
        await _record_possible_remote_copy(db, key, actor)


async def _record_possible_remote_copy(db: AsyncSession, key: str, actor: str) -> None:
    """Tombstone the key, file the approval-queue proposal to remove the possible copy (best effort) and audit it.

    The tombstone joins the delete's transaction (the caller commits), so the possible copy is never readable
    once the delete is durable; a failed audit rolls it back with the delete (#23199).
    """
    await record_backend_copy_tombstone(db, key, actor)
    try:
        await propose_remote_copy_removal(key)
        proposal = "filed"
    except ApprovalRefused as exc:  # no queue on a standalone SLM: the audit entry is then the durable record
        logger.warning("Remote-copy removal proposal for a deleted secret was not filed: %s", exc.reason)
        proposal = "unavailable"
    try:
        await slm_vault.record_remote_copy_possible(key, actor, proposal=proposal)
    except slm_vault.SlmVaultError as exc:
        await db.rollback()
        raise slm_vault.refusal_http(exc) from exc


async def _delete_legacy_row(db: AsyncSession, key: str, actor: str, *, audited: bool) -> None:
    """Delete the key's legacy row; audited unless the vault delete (*audited*) already wrote this delete's entry."""
    legacy = await _legacy_row(db, key)
    if legacy is None:
        return
    if not audited:
        await _audit_legacy_delete(db, key, actor)
    await db.delete(legacy)


async def _audit_legacy_delete(db: AsyncSession, key: str, actor: str) -> None:
    try:
        await slm_vault.record_legacy_delete(key, actor)
    except slm_vault.SlmVaultError as exc:
        await db.rollback()
        raise slm_vault.refusal_http(exc) from exc


@router.post("/apply", response_model=ApplySecretsResponse)
async def apply_secret(
    payload: ApplySecretsRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.SECURITY_MANAGE))],
) -> ApplySecretsResponse:
    """Propagate a stored secret to its dependent services (#11719).

    Re-renders only the env-file template(s) of the roles that consume this
    secret (see services.ansible_secrets._DEPENDENT_ROLES_BY_KEY) and
    restarts the affected systemd service(s), limited to the nodes hosting
    those roles -- no full role redeploy required.
    """
    dependent_roles = _DEPENDENT_ROLES_BY_KEY.get(payload.key)
    if not dependent_roles:
        raise _refused(status.HTTP_422_UNPROCESSABLE_CONTENT, "secret_not_applicable", [payload.key])

    target_node_ids = await _find_node_ids_for_roles(db, dependent_roles)
    if not target_node_ids:
        raise _refused(status.HTTP_404_NOT_FOUND, "no_node_uses_secret", [payload.key], dependent_roles)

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
    logger.info("Applying a secret to its dependent roles on nodes %s", target_node_ids)
    result = await executor.execute_playbook(
        playbook_name="apply-secrets.yml",
        limit=target_node_ids,
        extra_vars={"apply_roles_csv": ",".join(dependent_roles)},
    )
    logger.info("Apply-secrets on nodes %s: success=%s", target_node_ids, result["success"])
    return ApplySecretsResponse(
        success=result["success"],
        key=key,
        dependent_roles=dependent_roles,
        target_node_ids=target_node_ids,
        output=result["output"],
        returncode=result["returncode"],
    )
