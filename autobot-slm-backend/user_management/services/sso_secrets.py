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

    Constructed with an ``AsyncSession`` for the legacy fallback read path only.
    The primary store is the SLM vault; the session is never used for vault writes.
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
        from services import slm_vault

        sanitized = config.copy()
        for field in SENSITIVE_FIELDS:
            value = config.get(field)
            if not value:
                continue
            name = _vault_name(provider_id, field)
            try:
                operation = await slm_vault.set_secret(
                    None,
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
        return sanitized

    async def retrieve_secret(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Return the plaintext secret, resolved on every call: the SLM vault first, then the legacy reads."""
        from services import slm_vault

        if slm_vault.root_key_usable():
            value = await slm_vault.get_secret(None, _vault_name(provider_id, field))
            if value is not None:
                return value
        return await self._retrieve_legacy(provider_id, field)

    async def _retrieve_legacy(self, provider_id: uuid.UUID, field: str) -> str | None:
        """Read what an earlier version stored: a main-backend System vault copy, then the SystemSecret row."""
        from user_management.services.vault_client import (
            VaultClientError,
            VaultSecretNotFound,
            is_configured,
            vault_read,
        )

        # Rollout fallback: vault not provisioned → read straight from legacy.
        # strict: legacy is the PRIMARY store here, so corruption must raise.
        if not is_configured():
            return await _legacy_retrieve(self._session, provider_id, field, strict=True)

        # Try to resolve vault_id from the provider's stored config.
        vault_id = await self._resolve_vault_id(provider_id, field)

        if vault_id is not None:
            try:
                return await vault_read(vault_id)
            except VaultSecretNotFound:
                logger.warning(
                    "unified-vault: secret not found, falling back to legacy; field=%s provider=%s",
                    field,
                    provider_id,
                )
            except VaultClientError as exc:
                logger.error(
                    "unified-vault: read failed field=%s: %s; falling back to legacy",
                    field,
                    type(exc).__name__,
                )
        else:
            # vault_id not in config — try finding by name in vault listing.
            vault_id = await self._find_vault_id_by_name(provider_id, field)
            if vault_id is not None:
                try:
                    return await vault_read(vault_id)
                except VaultClientError as exc:
                    logger.warning(
                        "unified-vault: read-by-name failed field=%s provider=%s: %s; falling back to legacy",
                        field,
                        provider_id,
                        type(exc).__name__,
                    )

        # Legacy fallback (migration window only).
        return await _legacy_retrieve(self._session, provider_id, field)

    async def _delete_slm_entries(self, provider_id: uuid.UUID, actor: str | None) -> None:
        """Remove the provider's entries from the SLM vault (each audited), when the vault is configured."""
        from services import slm_vault

        if not slm_vault.root_key_usable():
            return
        for field in SENSITIVE_FIELDS:
            await slm_vault.delete_secret(None, _vault_name(provider_id, field), actor=actor or slm_vault.SERVICE_ACTOR)

    async def delete_secrets(self, provider_id: uuid.UUID, *, actor: str | None = None) -> None:
        """Delete all vault secrets for an SSO provider: the SLM vault's, and any earlier copies."""
        await self._delete_slm_entries(provider_id, actor)

        from user_management.services.vault_client import (
            VaultClientError,
            VaultSecretNotFound,
            is_configured,
            vault_delete,
        )

        # Rollout fallback: vault not provisioned → only legacy rows exist.
        if not is_configured():
            await self._delete_legacy(provider_id)
            return

        for field in SENSITIVE_FIELDS:
            vault_id = await self._resolve_vault_id(provider_id, field)
            if vault_id is None:
                vault_id = await self._find_vault_id_by_name(provider_id, field)
            if vault_id is None:
                continue
            try:
                await vault_delete(vault_id)
                logger.info("unified-vault: deleted SSO secret field=%s provider=%s", field, provider_id)
            except VaultSecretNotFound:
                pass  # already gone — idempotent
            except VaultClientError as exc:
                logger.warning("unified-vault: delete failed field=%s: %s", field, type(exc).__name__)

        # Also clean up legacy SystemSecret rows if present.
        await self._delete_legacy(provider_id)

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
            vault_id_str = provider.config.get(_vault_id_config_key(field))
            if vault_id_str:
                return uuid.UUID(vault_id_str)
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

    async def _delete_legacy(self, provider_id: uuid.UUID) -> None:
        """Remove legacy SystemSecret rows for a provider (cleanup after migration)."""
        try:
            from models.database import SystemSecret

            for field in SENSITIVE_FIELDS:
                key = _vault_name(provider_id, field)
                row = await self._session.execute(select(SystemSecret).where(SystemSecret.key == key))
                secret = row.scalar_one_or_none()
                if secret is not None:
                    await self._session.delete(secret)
        except Exception as exc:
            logger.warning("_delete_legacy failed for provider %s: %s", provider_id, type(exc).__name__)
