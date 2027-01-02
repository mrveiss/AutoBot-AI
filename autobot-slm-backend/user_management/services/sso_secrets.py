# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SSO secrets management in the SLM's own vault (#10153, #22630).

Secrets live in the SLM vault (``services.slm_vault``), sealed with the shared envelope. Writes go to
that vault and nowhere else; a save the vault cannot take fails (a ``VaultClientError`` subclass)
instead of landing in the legacy ``SystemSecret`` table.

Read path
---------
Every read resolves the secret on use, so a rotation takes effect with no restart. The SLM vault is
read first. Only until a field is re-entered or migrated does the read fall back to what an earlier
version stored: a copy in the main backend's System vault (``vault_client``), then the legacy
``SystemSecret`` row.

Secret naming in the vault
---------------------------
Each SSO provider field maps to a secret whose ``name`` is the canonical key used by the legacy store:

    ``sso:provider:{provider_id}:{field}``

Never log secret values.  Never expose them in exception messages.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services import slm_vault
from user_management.services import vault_client
from user_management.services.sso_secret_names import SENSITIVE_FIELDS
from user_management.services.sso_secret_names import SSO_SECRET_TYPE as _SECRET_TYPE
from user_management.services.sso_secret_names import sso_vault_name as _vault_name

logger = logging.getLogger(__name__)


def _vault_id_config_key(field: str) -> str:
    """Config key where the vault secret UUID is cached."""
    return f"{field}_vault_id"


async def _legacy_retrieve(
    session: AsyncSession, provider_id: uuid.UUID, field: str, *, strict: bool = False
) -> str | None:
    """Read from the legacy SystemSecret table.

    ``strict=True`` (vault not configured — the legacy table IS the primary
    store): failures propagate, and a decryption failure raises
    ``ValueError('Failed to decrypt secret <field>')`` so a corrupted secret
    surfaces instead of masquerading as "no secret stored" (#11798).
    ``strict=False`` (migration-window fallback behind the vault): all
    failures are logged and swallowed so the fallback never breaks the
    vault path.
    """
    try:
        from models.database import SystemSecret
        from services.encryption import decrypt_data

        key = _vault_name(provider_id, field)
        result = await session.execute(select(SystemSecret).where(SystemSecret.key == key))
        secret = result.scalar_one_or_none()
        if secret is None:
            return None
        try:
            return decrypt_data(secret.encrypted_value)
        except Exception as exc:
            raise ValueError(f"Failed to decrypt secret {field}") from exc
    except Exception as exc:
        if strict:
            raise
        logger.warning("legacy SSO secret fallback failed for field %s: %s", field, type(exc).__name__)
        return None


class SSOSecretsManager:
    """Manage SSO provider secrets in the SLM's own vault.

    Constructed with the request's ``AsyncSession`` (the users database). The primary store is the SLM vault, which
    lives in the main SLM database: a vault read opens its own short session there, and the writes (or deletes) of
    one save run in ONE transaction (``slm_vault.transaction``), committed together or not at all. The two
    databases cannot share a transaction, so a save writes the vault entries FIRST and the caller commits the
    provider row after; a provider commit that then fails leaves entries no provider references, which the retry
    rotates in place (idempotent) and the provider delete removes. Likewise a failed provider save can leave a
    ROTATED vault value without its provider update; a retry rewrites it in place.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Public interface (same surface as before — sso_service.py unchanged)
    # ------------------------------------------------------------------

    async def store_secrets(self, provider_id: uuid.UUID, config: dict, *, actor: str | None = None) -> dict:
        """Extract sensitive fields from config, seal them in the SLM vault, return the sanitized config.

        The sanitized config gains ``{field}_ref`` (the vault name) in place of the plaintext value, and
        loses any ``{field}_vault_id`` an earlier version stored. Idempotent: an existing entry of that
        name is rotated in place. Every value is checked before the first write and all fields are written in ONE
        vault transaction, so a field that fails leaves no earlier field of the same save replaced.
        """
        sanitized = config.copy()
        fields = [(field, config[field]) for field in SENSITIVE_FIELDS if config.get(field)]
        for field, value in fields:
            if not isinstance(value, str):
                raise ValueError(f"SSO secret field {field} must be a string")
        if not fields:
            return sanitized
        async with slm_vault.transaction() as vault_db:
            for field, value in fields:
                await self._store_field(vault_db, provider_id, field, value, actor, sanitized)
        return sanitized

    async def _store_field(
        self, vault_db: AsyncSession, provider_id: uuid.UUID, field: str, value: str, actor: str | None, sanitized: dict
    ) -> None:
        """Seal one field in the SLM vault (in *vault_db*) and swap its plaintext in *sanitized* for the vault name."""
        name = _vault_name(provider_id, field)
        try:
            # A save is the newest write: a value staged by an earlier rotation must not be promoted over it later.
            await slm_vault.delete_pending(vault_db, name, actor=actor or slm_vault.SERVICE_ACTOR)
            await slm_vault.set_secret(
                vault_db,  # the vault's transaction: the request's own session is the users database
                name,
                value,
                secret_type=_SECRET_TYPE,
                actor=actor or slm_vault.SERVICE_ACTOR,
                category="sso",
                description=f"SSO {field} for provider {provider_id}",
            )
        except slm_vault.SlmVaultError as exc:
            logger.error("slm-vault: failed to store SSO secret field=%s: %s", field, type(exc).__name__)
            raise
        logger.info(
            "slm-vault: stored SSO secret field=%s provider=%s", field, provider_id
        )  # the vault audits the operation
        sanitized[f"{field}_ref"] = name
        sanitized.pop(field, None)
        sanitized.pop(_vault_id_config_key(field), None)

    async def retrieve_secret(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Return the plaintext secret, resolved on every call: the SLM vault first, then the legacy reads."""
        name = _vault_name(provider_id, field)
        if await slm_vault.readable_or_refuse(None, name):  # raises when an entry exists the key cannot open
            value = await slm_vault.get_secret(None, name)
            if value is not None:
                return value
        return await self._retrieve_legacy(provider_id, field)

    async def _retrieve_legacy(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Read what an earlier version stored: a main-backend System vault copy, then the SystemSecret row."""

        # Rollout fallback: vault not provisioned → read straight from legacy.
        # strict: legacy is the PRIMARY store here, so corruption must raise.
        if not vault_client.is_configured():
            return await _legacy_retrieve(self._session, provider_id, field, strict=True)
        value = await self._read_backend_copy(provider_id, field)
        if value is not None:
            return value
        return await _legacy_retrieve(self._session, provider_id, field)  # migration window only

    async def _read_backend_copy(self, provider_id: uuid.UUID, field: str) -> str | None:
        """The main backend's copy: by the id in the provider's config, else found by name; ``None`` on any miss."""

        vault_id = await self._resolve_vault_id(provider_id, field)
        if vault_id is None:
            vault_id = await self._find_vault_id_by_name(provider_id, field)
        if vault_id is None:
            return None
        try:
            return await vault_client.vault_read(vault_id)
        except vault_client.VaultSecretNotFound:
            logger.warning("unified-vault: secret not found, falling back; field=%s provider=%s", field, provider_id)
        except vault_client.VaultClientError as exc:
            logger.error("unified-vault: read failed field=%s: %s; falling back", field, type(exc).__name__)
        return None

    async def _delete_slm_entries(self, vault_db: AsyncSession, provider_id: uuid.UUID, actor: str | None) -> set[str]:
        """Remove the provider's entries and any value staged for them from the SLM vault in *vault_db*; the fields hit.

        Each removal is audited. An audit that cannot be stored for a later field rolls back the earlier removals when
        the caller's transaction ends in failure, so a provider the caller then keeps never loses just one credential.
        A staged value (a value rotation not yet promoted) goes with its field: it is the same credential's transient
        copy, and the provider that owned it is gone.
        """
        removed: set[str] = set()
        who = actor or slm_vault.SERVICE_ACTOR
        for field in SENSITIVE_FIELDS:  # a delete needs no key, so an unusable root key must not leave an entry
            name = _vault_name(provider_id, field)
            await slm_vault.delete_pending(vault_db, name, actor=who)
            if await slm_vault.delete_secret(vault_db, name, actor=who):
                removed.add(field)
        return removed

    async def delete_secrets(self, provider_id: uuid.UUID, *, actor: str | None = None) -> None:
        """Delete every copy of an SSO provider's secrets (an admin asked): the SLM vault's, the earlier ones.

        A field whose only copy was an earlier one (no vault entry) is audited as a legacy delete.

        Lock hold: the shared rotation lock lasts the whole vault transaction, across each main-backend call. Each is
        bounded by ``vault_client``'s ``SLM_VAULT_CLIENT_TIMEOUT`` (10s default, per request), so the hold is at most
        (list + delete) x fields x that timeout; the legacy delete is a database call. A rewrap waits at most that long.
        """
        # One vault transaction spans the whole delete. Its rotation guard runs FIRST: a main-backend copy removed
        # before a refusal (503 upstream, provider kept) could not be restored, so a refusal must precede every
        # external delete. The earlier copies then go before the SLM entries: a refusal there must leave the current
        # SLM entries in place, else the next read would serve the superseded copy.
        copies: set[str] = set()
        in_vault: set[str] = set()
        committed = False
        try:
            async with slm_vault.transaction() as vault_db:
                await slm_vault.ensure_writable(vault_db)
                await self._delete_backend_copies(provider_id, copies)
                legacy = await self._delete_legacy(provider_id)
                in_vault = await self._delete_slm_entries(vault_db, provider_id, actor)
            committed = True
        finally:  # a cancelled delete too; shielded, so a second cancellation does not cut the entries short
            gone = copies - in_vault if committed else copies
            unrecorded = await asyncio.shield(self._record_gone_copies(provider_id, gone, actor))
        if unrecorded is not None:
            raise unrecorded
        for field in sorted(legacy - in_vault - copies):
            await slm_vault.record_legacy_delete(
                _vault_name(provider_id, field), actor or slm_vault.SERVICE_ACTOR, db=self._session
            )

    async def _record_gone_copies(
        self, provider_id: uuid.UUID, fields: set[str], actor: str | None
    ) -> slm_vault.SlmVaultError | None:
        """Audit main-backend copies that are gone already, whatever became of the rest of the delete.

        Each field is recorded on its own. An entry that cannot be stored is logged, and the first such error is
        returned, not raised, so it never hides the error the delete itself ended with.
        """
        failed = None
        for field in sorted(fields):
            try:
                await slm_vault.record_legacy_delete(
                    _vault_name(provider_id, field), actor or slm_vault.SERVICE_ACTOR, db=None, store="main-backend"
                )
            except slm_vault.SlmVaultError as exc:
                logger.error(
                    "unified-vault: a removed copy has no audit entry; field=%s provider=%s", field, provider_id
                )
                failed = failed or exc
        return failed

    async def _delete_backend_copies(self, provider_id: uuid.UUID, removed: set[str]) -> None:
        """Remove the main backend's copies, when it is provisioned (else only legacy rows exist).

        Each field goes into *removed* once its copy is gone, so the caller knows them also when a later one fails.
        """

        if not vault_client.is_configured():
            return
        for field in SENSITIVE_FIELDS:
            vault_id = await self._resolve_vault_id(provider_id, field)
            if vault_id is None:  # strict: a listing that failed must refuse the delete, not read as "no copy"
                vault_id = await self._find_vault_id_by_name(provider_id, field, strict=True)
            if vault_id is not None and await vault_client.delete_backend_copy(vault_id):
                removed.add(field)
                logger.info("unified-vault: deleted SSO secret field=%s provider=%s", field, provider_id)

    async def has_plaintext_secrets(self, config: dict) -> bool:
        """Return True when config contains un-migrated plaintext secrets."""
        return any(field in config for field in SENSITIVE_FIELDS)

    async def migrate_plaintext_to_secrets(self, provider_id: uuid.UUID, config: dict) -> dict:
        """Migrate plaintext secrets in config to the unified vault (idempotent)."""
        if not await self.has_plaintext_secrets(config):
            return config
        logger.info("migrating plaintext SSO secrets to unified vault for provider %s", provider_id)
        return await self.store_secrets(provider_id, config)

    # ------------------------------------------------------------------
    # One-shot vault migration helper (called from migration script)
    # ------------------------------------------------------------------

    async def _resolve_vault_id(self, provider_id: uuid.UUID, field: str) -> uuid.UUID | None:
        """Look up the vault UUID from the provider's persisted config (fast path)."""
        try:
            from sqlalchemy import select as sa_select

            from user_management.models.sso import SSOProvider

            row = await self._session.execute(sa_select(SSOProvider).where(SSOProvider.id == provider_id))
            provider = row.scalar_one_or_none()
            if provider is None:
                return None

            return vault_client.copy_id_or_none(
                provider.config.get(_vault_id_config_key(field)), label=f"provider={provider_id} field={field}"
            )
        except Exception as exc:
            logger.warning(
                "unified-vault: vault_id lookup failed field=%s provider=%s: %s",
                field,
                provider_id,
                type(exc).__name__,
            )
        return None

    async def _find_vault_id_by_name(
        self, provider_id: uuid.UUID, field: str, *, strict: bool = False
    ) -> uuid.UUID | None:
        """Scan vault listing to find a secret by canonical name (slow path).

        A listing that cannot be read is a miss for a read. With *strict* (a delete) it raises
        ``VaultClientError`` instead: "no copy" must mean the listing was read and held none.
        """

        target = _vault_name(provider_id, field)
        try:
            entries = await vault_client.vault_list()
        except vault_client.VaultClientError:
            if strict:
                raise
            return None
        for entry in entries:
            if entry.get("name") == target:
                return uuid.UUID(entry["id"])
        return None

    async def _delete_legacy(self, provider_id: uuid.UUID) -> set[str]:
        """Remove legacy SystemSecret rows for a provider (cleanup after migration); the fields that had one."""
        removed: set[str] = set()
        try:
            from models.database import SystemSecret

            for field in SENSITIVE_FIELDS:
                key = _vault_name(provider_id, field)
                row = await self._session.execute(select(SystemSecret).where(SystemSecret.key == key))
                secret = row.scalar_one_or_none()
                if secret is not None:
                    await self._session.delete(secret)
                    removed.add(field)
        except Exception as exc:
            logger.warning("_delete_legacy failed for provider %s: %s", provider_id, type(exc).__name__)
        return removed
