# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SSO client-secret rotation service (#10154).

Two rotation modes:
- **KEK rotation** (``rotate_kek``): rewrap the vault DEK under a new root key;
  the sealed plaintext is unchanged.  Use this for periodic key-hygiene cycles.
- **Value rotation** (``rotate_value``): operator supplies a new client secret;
  the vault re-seals with a fresh DEK.  Use this when the secret is changed at
  the IdP.

Warn-on-stale
-------------
Each SSO secret stores its last-rotation timestamp as ``{field}_rotated_at`` in
the provider's config JSONB.  When the age exceeds ``SSO_SECRET_MAX_AGE_DAYS``
(module-level constant derived from env var — never hard-coded) a warning is
surfaced in the log AND returned in the rotation-status response so the
``/health`` dashboard (#10156) can display it.

Audit
-----
Every rotation writes an ``SlmNodeAuditLog`` row (category="security", action="rotate_kek"
or "rotate_value") so there is a rotation history per provider. That table is in the control-plane
database, so the row is written on its own session, never on the request's users-database one.

Never log secret values.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.time_utils import utc_timestamp
from services import slm_vault
from user_management.models.sso import SSOProvider
from user_management.services import vault_client
from user_management.services.sso_secret_names import SENSITIVE_FIELDS, SSO_SECRET_TYPE, sso_vault_name

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Module-level constant: max secret age before a staleness warning is emitted.
# Never hard-coded — reads from env; falls back to 90 days.
# Pattern mirrors autobot-backend/chat_history/cache.py.
# ---------------------------------------------------------------------------
_DEFAULT_MAX_AGE_DAYS = 90


def _resolve_max_age_days() -> int:
    raw = os.getenv("SSO_SECRET_MAX_AGE_DAYS", str(_DEFAULT_MAX_AGE_DAYS))
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "SSO_SECRET_MAX_AGE_DAYS=%r is not an integer; falling back to %d days",
            raw,
            _DEFAULT_MAX_AGE_DAYS,
        )
        return _DEFAULT_MAX_AGE_DAYS
    if value <= 0:
        logger.warning(
            "SSO_SECRET_MAX_AGE_DAYS=%d must be positive; falling back to %d days",
            value,
            _DEFAULT_MAX_AGE_DAYS,
        )
        return _DEFAULT_MAX_AGE_DAYS
    return value


SSO_SECRET_MAX_AGE_DAYS: int = _resolve_max_age_days()


class SSORotationError(Exception):
    """Raised when a rotation operation fails."""


class SSORotationUnavailable(SSORotationError):
    """The vault refuses the write for now (a root-key rotation is in progress): the caller answers 503, not 400."""


def _rotated_at_key(field: str) -> str:
    return f"{field}_rotated_at"


def _staged_at_key(field: str) -> str:
    """The provider-config key holding when a value rotation was staged, until its promotion lands (#23201)."""
    return f"{field}_rotation_staged_at"


def _vault_id_key(field: str) -> str:
    return f"{field}_vault_id"


def _is_stale(rotated_at_iso: str | None) -> bool:
    """Return True when the secret has not been rotated within max-age window."""
    if rotated_at_iso is None:
        return True  # unknown age → treat as stale
    try:
        rotated_at = datetime.fromisoformat(rotated_at_iso)
    except ValueError:
        return True
    if rotated_at.tzinfo is None:
        rotated_at = rotated_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - rotated_at > timedelta(days=SSO_SECRET_MAX_AGE_DAYS)


async def _write_audit(
    *,
    provider_id: uuid.UUID,
    action: str,
    actor_id: str | None,
    details: dict[str, Any],
    done: str,
) -> None:
    """Append an audit row for this rotation event (best-effort).

    Reuses the canonical ``create_audit_log`` helper so the row matches the
    ``slm_node_audit_logs`` schema (``log_id``/``user_id``/``extra_data`` — there is no
    ``actor_id``/``details`` column). *done* names only what the vault has already committed: the
    provider row is committed later, by the caller. A failure here never aborts the rotation.
    """
    try:
        from api.security import create_audit_log
        from services.database import db_service

        async with db_service.session() as audit_db:
            await create_audit_log(
                audit_db,
                category="security",
                action=action,
                user_id=actor_id,
                resource_type="sso_provider",
                resource_id=str(provider_id),
                description=f"SSO secret {action} for field {details.get('field')}: {done}",
                extra_data=details,
            )
    except Exception as exc:
        logger.warning("SSO rotation audit write failed: %s", type(exc).__name__)


def _why(exc: vault_client.VaultClientError) -> str:
    """The reason an API may show: the SLM vault's fixed text, else the class (a client error quotes the response)."""
    return exc.detail if isinstance(exc, slm_vault.SlmVaultError) else type(exc).__name__


def _require_secret_field(field: str) -> None:
    """``SSORotationError`` unless *field* is one an SSO provider keeps a secret in (never creates an orphan entry)."""
    if field not in SENSITIVE_FIELDS:
        raise SSORotationError(f"{field!r} is not an SSO secret field")


async def _load_provider(session: AsyncSession, provider_id: uuid.UUID, *, lock: bool = False) -> Any:
    """The provider row; ``SSORotationError`` if absent.

    *lock* holds it against a concurrent update until the commit AND re-reads it into an already-loaded instance
    (``populate_existing``): the SLM sessions use ``expire_on_commit=False``, and ``FOR UPDATE`` alone leaves a cached
    ``config`` as it was, so a compare-and-set or merge would run on this request's own stale snapshot.
    """
    query = select(SSOProvider).where(SSOProvider.id == provider_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.execute(query)
    provider = row.scalar_one_or_none()
    if provider is None:
        raise SSORotationError(f"SSO provider {provider_id} not found")
    return provider


async def _update_provider_config(session: AsyncSession, provider_id: uuid.UUID, updates: dict[str, Any]) -> None:
    """Merge *updates* into the provider's config JSONB and flush; the row is locked, so two merges never interleave."""
    provider = await _load_provider(session, provider_id, lock=True)
    provider.config = {**provider.config, **updates}
    await session.flush()


def check_staleness(provider_id: uuid.UUID, config: dict[str, Any], fields: list[str] | None = None) -> dict[str, Any]:
    """Return a staleness report for a provider's secrets.

    Returns a dict mapping each field to whether it is stale, plus its
    last-rotation timestamp.  Suitable for embedding in a health response.
    """
    fields = fields or ["client_secret", "bind_password"]
    report: dict[str, Any] = {}
    for field in fields:
        rotated_at = config.get(_rotated_at_key(field))
        stale = _is_stale(rotated_at)
        if stale:
            logger.warning("SSO secret stale: provider=%s field=%s last_rotated=%s", provider_id, field, rotated_at)
        report[field] = {
            "stale": stale,
            "last_rotated_at": rotated_at,
            "max_age_days": SSO_SECRET_MAX_AGE_DAYS,
        }
    return report


async def _backend_vault_id(session: AsyncSession, provider_id: uuid.UUID, field: str) -> uuid.UUID:
    """The main-backend vault id a provider's field is held under; ``SSORotationError`` when it holds none."""
    provider = await _load_provider(session, provider_id)
    stored = provider.config.get(_vault_id_key(field))
    copy_id = vault_client.copy_id_or_none(stored, label=f"provider={provider_id} field={field}")
    if copy_id is None:
        raise SSORotationError(
            f"field {field!r} has no usable vault_id in config for provider {provider_id}: "
            "it is not held in the main backend's vault"
        )
    return copy_id


async def _slm_located(name: str) -> dict[str, Any]:
    """Where a just-rewrapped SLM vault entry is held; the route answers with its id, as rotate_value does."""
    entry = await slm_vault.get_entry(None, name)
    if entry is None:  # the entry went between the rewrap and this read
        raise SSORotationError("KEK rotation: the vault entry vanished after the rewrap")
    return {"vault_id": str(entry.secret_id), "vault_name": name}


async def rotate_kek(
    session: AsyncSession,
    *,
    provider_id: uuid.UUID,
    field: str,
    new_root_key_b64: str,
    actor_id: str | None = None,
) -> dict[str, Any]:
    """Rewrap the vault DEK for one SSO secret field under a new root key.

    The sealed plaintext is unchanged (key-hygiene rotation only).
    Returns metadata from the vault response.

    ``rewrap_secret`` also moves a staged ``<name>:pending`` row, even when the active entry is not in the SLM vault
    (it returns ``False`` then). That move marks the rotation and is committed on its own, so a failure of the
    main-backend fallback below leaves it in place: a retry finds it already moved (idempotent), never half-undone.
    """

    name = sso_vault_name(provider_id, field)
    try:
        if await slm_vault.rotation().rewrap_secret(
            None, name, new_root_key_b64, actor=actor_id or slm_vault.SERVICE_ACTOR
        ):
            located = await _slm_located(name)
            return await _finish_rewrap(session, provider_id, field, actor_id, located)
        # Not in the SLM vault: an entry saved by an earlier version, held under an id in the main backend.
        vault_id = await _backend_vault_id(session, provider_id, field)
        meta = await vault_client.vault_rewrap_kek(vault_id, new_root_key_b64)
    except (vault_client.VaultClientError, slm_vault.SlmVaultError) as exc:
        raise SSORotationError(f"KEK rotation failed for provider {provider_id} field {field}: {_why(exc)}") from exc
    return await _finish_rewrap(session, provider_id, field, actor_id, {"vault_id": str(vault_id), **meta})


async def _finish_rewrap(
    session: AsyncSession, provider_id: uuid.UUID, field: str, actor_id: str | None, located: dict[str, Any]
) -> dict[str, Any]:
    """Timestamp and audit a completed rewrap; *located* says where the entry is held."""
    now_iso = utc_timestamp()
    await _update_provider_config(session, provider_id, {_rotated_at_key(field): now_iso})
    details = {"field": field, "rotated_at": now_iso, **{k: v for k, v in located.items() if k.startswith("vault_")}}
    await _write_audit(
        provider_id=provider_id, action="rotate_kek", actor_id=actor_id, details=details, done="vault entry rewrapped"
    )
    logger.info("SSO KEK rotation complete: provider=%s field=%s", provider_id, field)
    return {"rotated_at": now_iso, "action": "rotate_kek", **located}


async def _stage_pending(name: str, new_value: str, actor_id: str | None, what: str) -> str:
    """Write the pending vault value; a root-key rotation in progress is ``SSORotationUnavailable`` (a 503)."""
    try:
        return await slm_vault.set_pending(
            None, name, new_value, secret_type=SSO_SECRET_TYPE, actor=actor_id or slm_vault.SERVICE_ACTOR
        )
    except slm_vault.SlmVaultRotationInProgress as exc:
        raise SSORotationUnavailable(slm_vault.ROTATION_IN_PROGRESS_DETAIL) from exc
    except slm_vault.SlmVaultError as exc:
        raise SSORotationError(f"value rotation failed for {what}: {_why(exc)}") from exc


async def rotate_value(
    session: AsyncSession,
    *,
    provider_id: uuid.UUID,
    field: str,
    new_value: str,
    actor_id: str | None = None,
) -> dict[str, Any]:
    """Stage a new SSO secret value as PENDING in the SLM vault and record the rotation on the provider (#23201).

    Two-phase: the vault and the users database cannot share a transaction, so the new value is written pending
    beside the active one (still served) and the provider update is added to *session* uncommitted. The caller
    commits *session*, then calls :func:`promote_rotation`; a failed save leaves the active credential and status as
    they were, and the pending value waits for a retry.
    """
    _require_secret_field(field)
    await _load_provider(session, provider_id)
    name = sso_vault_name(provider_id, field)
    operation = await _stage_pending(name, new_value, actor_id, f"provider {provider_id} field {field}")
    now_iso = utc_timestamp()
    await _update_provider_config(session, provider_id, {_staged_at_key(field): now_iso})
    details = {"field": field, "vault_name": name, "staged_at": now_iso}
    await _write_audit(
        provider_id=provider_id,
        action="rotate_value",
        actor_id=actor_id,
        details=details,
        done="new value staged in the vault, not yet active",
    )
    logger.info("SSO value rotation staged: provider=%s field=%s", provider_id, field)
    staged = slm_vault.staged_token(new_value)  # what promote_rotation must find pending, or it refuses
    return {"vault_id": None, "rotated_at": now_iso, "action": "rotate_value", "operation": operation, "staged": staged}


async def record_promoted_rotation(session: AsyncSession, provider_id: uuid.UUID, field: str, rotated_at: str) -> bool:
    """Stamp the field rotated, once its promotion landed: the health report never shows a rotation that is not active.

    The caller commits *session*. ``rotated_at`` is the staged timestamp :func:`rotate_value` returned, and it must
    still be the provider's staged one (read under the row lock): a later request restaged it, or already completed
    and cleared it, so this completion is obsolete and ``False`` is returned with the newer metadata untouched.
    """
    provider = await _load_provider(session, provider_id, lock=True)
    if provider.config.get(_staged_at_key(field)) != rotated_at:
        logger.warning("SSO value rotation completion obsolete: provider=%s field=%s", provider_id, field)
        return False
    await _update_provider_config(
        session, provider_id, {_rotated_at_key(field): rotated_at, _staged_at_key(field): None}
    )
    return True


async def promote_rotation(
    *, provider_id: uuid.UUID, field: str, actor_id: str | None = None, staged: str | None = None
) -> str:
    """Make the pending value :func:`rotate_value` staged current, once the provider commit has landed.

    Returns the active vault entry's id. Idempotent: with nothing pending (an earlier promotion landed) it
    returns the current entry's id. ``SSORotationError`` when the vault refuses or the entry is absent, or when
    the pending value is not the *staged* one (a later request replaced it).
    """
    _require_secret_field(field)
    name = sso_vault_name(provider_id, field)
    try:
        vault_id = await slm_vault.promote_pending(None, name, actor=actor_id or slm_vault.SERVICE_ACTOR, staged=staged)
        entry = None if vault_id else await slm_vault.get_entry(None, name)
    except slm_vault.SlmVaultError as exc:
        raise SSORotationError(f"value rotation could not be promoted for provider {provider_id}/{field}") from exc
    if vault_id is None and entry is None:
        raise SSORotationError(f"value rotation failed for provider {provider_id} field {field}: nothing pending")
    logger.info("SSO value rotation promoted: provider=%s field=%s", provider_id, field)
    return vault_id or str(entry.secret_id)
