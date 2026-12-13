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

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def _slm_vault():
    """The SLM vault module, resolved at call time: one import for the whole module instead of one per function.

    Kept out of the module header because ``services.slm_vault`` imports ``user_management.services`` (the cycle
    ``api_key_service`` documents) and callers' tests replace ``services.slm_vault`` in ``sys.modules`` per test.
    """
    from services import slm_vault

    return slm_vault


# Sensitive fields extracted from provider config before persistence.
SENSITIVE_FIELDS: list[str] = ["client_secret", "bind_password"]

# Vault secret type label stored with each secret entry. This is a category
# label for the `secret_type` API field, NOT a credential — Bandit B105 fires
# only because the variable name contains "SECRET".
_SECRET_TYPE = "sso-credential"  # nosec B105  # type label, not a hardcoded secret


def _vault_name(provider_id: uuid.UUID, field: str) -> str:
    """Canonical vault secret name — mirrors the legacy SystemSecret key."""
    return f"sso:provider:{provider_id}:{field}"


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

    Constructed with the request's ``AsyncSession``. The primary store is the SLM vault: ``store_secrets``
    writes every field through that session, so the fields and the provider row commit or roll back together
    (the caller commits). Reads and deletes open their own short sessions.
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
        name is rotated in place.
        """
        sanitized = config.copy()
        for field in SENSITIVE_FIELDS:
            if config.get(field):
                await self._store_field(provider_id, field, config[field], actor, sanitized)
        return sanitized

    async def _store_field(
        self, provider_id: uuid.UUID, field: str, value: str, actor: str | None, sanitized: dict
    ) -> None:
        """Seal one field in the SLM vault and swap its plaintext in *sanitized* for the vault name."""
        slm_vault = _slm_vault()
        name = _vault_name(provider_id, field)
        try:
            operation = await slm_vault.set_secret(
                self._session,  # the request's session: every field of a save commits or rolls back together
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
        logger.info("slm-vault: %s SSO secret field=%s provider=%s", operation, field, provider_id)
        sanitized[f"{field}_ref"] = name
        sanitized.pop(field, None)
        sanitized.pop(_vault_id_config_key(field), None)

    async def retrieve_secret(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Return the plaintext secret, resolved on every call: the SLM vault first, then the legacy reads."""
        slm_vault = _slm_vault()
        name = _vault_name(provider_id, field)
        if await slm_vault.readable_or_refuse(None, name):  # raises when an entry exists the key cannot open
            value = await slm_vault.get_secret(None, name)
            if value is not None:
                return value
        return await self._retrieve_legacy(provider_id, field)

    async def _retrieve_legacy(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Read what an earlier version stored: a main-backend System vault copy, then the SystemSecret row."""
        from user_management.services.vault_client import is_configured

        # Rollout fallback: vault not provisioned → read straight from legacy.
        # strict: legacy is the PRIMARY store here, so corruption must raise.
        if not is_configured():
            return await _legacy_retrieve(self._session, provider_id, field, strict=True)
        value = await self._read_backend_copy(provider_id, field)
        if value is not None:
            return value
        return await _legacy_retrieve(self._session, provider_id, field)  # migration window only

    async def _read_backend_copy(self, provider_id: uuid.UUID, field: str) -> str | None:
        """The main backend's copy: by the id in the provider's config, else found by name; ``None`` on any miss."""
        from user_management.services.vault_client import VaultClientError, VaultSecretNotFound, vault_read

        vault_id = await self._resolve_vault_id(provider_id, field)
        if vault_id is None:
            vault_id = await self._find_vault_id_by_name(provider_id, field)
        if vault_id is None:
            return None
        try:
            return await vault_read(vault_id)
        except VaultSecretNotFound:
            logger.warning("unified-vault: secret not found, falling back; field=%s provider=%s", field, provider_id)
        except VaultClientError as exc:
            logger.error("unified-vault: read failed field=%s: %s; falling back", field, type(exc).__name__)
        return None

    async def _delete_slm_entries(self, provider_id: uuid.UUID, actor: str | None) -> set[str]:
        """Remove the provider's entries from the SLM vault (each audited); the fields that had one."""
        slm_vault = _slm_vault()
        removed: set[str] = set()
        for field in SENSITIVE_FIELDS:  # a delete needs no key, so an unusable root key must not leave an entry
            name = _vault_name(provider_id, field)
            if await slm_vault.delete_secret(None, name, actor=actor or slm_vault.SERVICE_ACTOR):
                removed.add(field)
        return removed

    async def delete_secrets(self, provider_id: uuid.UUID, *, actor: str | None = None) -> None:
        """Delete every copy of an SSO provider's secrets (an admin asked): the SLM vault's, the earlier ones.

        A field whose only copy was an earlier one (no vault entry) is audited as a legacy delete.
        """
        slm_vault = _slm_vault()
        in_vault = await self._delete_slm_entries(provider_id, actor)
        earlier = await self._delete_backend_copies(provider_id) | await self._delete_legacy(provider_id)
        for field in sorted(earlier - in_vault):
            await slm_vault.record_legacy_delete(_vault_name(provider_id, field), actor or slm_vault.SERVICE_ACTOR)

    async def _delete_backend_copies(self, provider_id: uuid.UUID) -> set[str]:
        """Remove the main backend's copies, when it is provisioned (else only legacy rows exist); the fields hit."""
        from user_management.services.vault_client import delete_backend_copy, is_configured

        removed: set[str] = set()
        if not is_configured():
            return removed
        for field in SENSITIVE_FIELDS:
            vault_id = await self._resolve_vault_id(provider_id, field)
            if vault_id is None:
                vault_id = await self._find_vault_id_by_name(provider_id, field)
            if vault_id is not None and await delete_backend_copy(vault_id):
                removed.add(field)
                logger.info("unified-vault: deleted SSO secret field=%s provider=%s", field, provider_id)
        return removed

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
            from user_management.services.vault_client import copy_id_or_none

            return copy_id_or_none(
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

    async def _find_vault_id_by_name(self, provider_id: uuid.UUID, field: str) -> uuid.UUID | None:
        """Scan vault listing to find a secret by canonical name (slow path)."""
        from user_management.services.vault_client import VaultClientError, vault_list

        target = _vault_name(provider_id, field)
        try:
            entries = await vault_list()
            for entry in entries:
                if entry.get("name") == target:
                    return uuid.UUID(entry["id"])
        except VaultClientError:
            pass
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
