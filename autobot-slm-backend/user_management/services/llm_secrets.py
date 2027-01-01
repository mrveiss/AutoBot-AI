# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLM provider api_key storage in the SLM's own vault (#10503, #22630).

Sensitive fields are extracted from LLM provider config before persistence and sealed into the SLM
vault (``services.slm_vault``) under a canonical name; the persisted provider keeps only an
``api_key_ref`` naming it. Writes go to the vault and nowhere else: when the vault cannot be used the
save fails (a ``VaultClientError``, answered 503) instead of falling back to an inline encryption.

Reads resolve the key on every use, vault first. Only until a provider's key is re-entered or migrated,
the read falls back to what an earlier version stored: a copy in the main backend's System vault
(``api_key_vault_id``, read through ``vault_client``), then the inline-encrypted ``api_key``.

Secret naming in the vault:
    ``llm:provider:{provider_name}:api_key``

Never log secret values.  Never expose them in exception messages.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.secret_redaction import LEGACY_PLACEHOLDERS, LOG_MASK, REDACTED_PLACEHOLDER
from services import slm_vault
from user_management.services import vault_client

logger = logging.getLogger(__name__)


# The only sensitive field in an LLM provider config entry.
_SENSITIVE_FIELD = "api_key"
_SECRET_TYPE = "llm-api-key"  # nosec B105  # type label, not a hardcoded secret
_VAULT_ID_KEY = "api_key_vault_id"
_REF_KEY = "api_key_ref"
_REF_PREFIX = "llm:provider:"  # every entry this module seals is named under it (see _vault_name)


def _vault_name(provider_name: str) -> str:
    """Canonical vault secret name for an LLM provider api_key."""
    return f"llm:provider:{provider_name}:api_key"


# ---------------------------------------------------------------------------
# Legacy fallback helpers (inline AES-GCM encrypted value)
# ---------------------------------------------------------------------------


def _decrypt(encrypted: str) -> str:
    from services.encryption import decrypt_data

    return decrypt_data(encrypted)


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


async def store_provider_api_key(
    provider_name: str, provider_dict: dict[str, Any], *, actor: str | None = None, db: AsyncSession | None = None
) -> dict[str, Any]:
    """Extract ``api_key`` from *provider_dict*, seal it in the SLM vault, return a sanitized copy.

    The returned dict has ``api_key`` removed and ``api_key_ref`` set to the canonical vault name.
    Idempotent: a stored key is rotated in place. With *db* (the request's session) the write commits or rolls
    back with the caller's save, so a save that fails later leaves no earlier provider's key replaced.
    Raises ``VaultClientError`` (a subclass) when the vault cannot be used; nothing is written inline.
    """
    api_key = provider_dict.get(_SENSITIVE_FIELD)
    if not api_key:
        return provider_dict

    name = _vault_name(provider_name)
    if len(name) > slm_vault.NAME_MAX_LENGTH:  # the entry could not be stored: refuse before any write, and say why
        raise ProviderNameTooLong(
            f"provider name is too long: its vault entry name exceeds {slm_vault.NAME_MAX_LENGTH} characters"
        )
    try:
        await slm_vault.set_secret(db, name, api_key, secret_type=_SECRET_TYPE, actor=actor or slm_vault.SERVICE_ACTOR)
    except slm_vault.SlmVaultError as exc:
        logger.error("slm-vault: failed to store LLM api_key provider=%s: %s", provider_name, type(exc).__name__)
        raise
    logger.info("slm-vault: stored LLM api_key for provider=%s", provider_name)  # the vault audits set vs rotate

    # The earlier backend copy's id stays as cleanup metadata: a later delete of the provider removes that copy too.
    sanitized = {k: v for k, v in provider_dict.items() if k != _SENSITIVE_FIELD}
    sanitized["api_key_ref"] = name
    return sanitized


async def retrieve_provider_api_key(provider_name: str, provider_dict: dict[str, Any]) -> str:
    """Return plaintext api_key for a provider, resolved on every call.

    Primary: the SLM vault entry the provider's stored ``api_key_ref`` names (never one found by the provider's
    name, which the generic Secrets API lets another row share), so a rotation is served at once with no restart.
    Fallback, until the key is re-entered or migrated, or with no reference: the earlier main-backend vault copy,
    then the inline-encrypted value. Returns ``""`` when no key is stored.
    """
    ref = _valid_ref(provider_dict)
    if ref and await slm_vault.readable_or_refuse(None, ref):  # raises when an entry exists the key cannot open
        value = await _llm_vault_value(ref)
        if value is not None:
            return value
    return await _legacy_retrieve(provider_name, provider_dict)


async def _llm_vault_value(ref: str) -> str | None:
    """The value of the entry *ref* names, only when that entry is an LLM credential; else None."""
    entry = await slm_vault.get_entry(None, ref)
    if entry is None or entry.secret_type != _SECRET_TYPE:
        return None
    return await slm_vault.get_secret(None, ref)


async def _legacy_retrieve(provider_name: str, provider_dict: dict[str, Any]) -> str:
    """Read what an earlier version stored: a main-backend System vault copy, then the inline value."""

    copy_id = vault_client.copy_id_or_none(provider_dict.get(_VAULT_ID_KEY), label=f"provider={provider_name}")
    if copy_id and vault_client.is_configured():
        try:
            return await vault_client.vault_read(copy_id)
        except vault_client.VaultSecretNotFound:
            logger.warning("legacy LLM api_key copy not found provider=%s, falling back", provider_name)
        except vault_client.VaultClientError as exc:
            logger.error(
                "legacy LLM api_key read failed provider=%s: %s; falling back", provider_name, type(exc).__name__
            )
    raw = provider_dict.get(_SENSITIVE_FIELD, "")
    return _decrypt(raw) if raw else ""


def has_stored_key(provider_dict: dict[str, Any]) -> bool:
    """Whether a stored provider entry holds or references an api_key (any storage shape)."""
    return any(provider_dict.get(field) for field in _SECRET_REF_FIELDS)


def _valid_ref(provider_dict: dict[str, Any]) -> str | None:
    """The entry's ``api_key_ref`` when it is a well-formed SLM vault reference, else None."""
    ref = provider_dict.get(_REF_KEY)
    return ref if isinstance(ref, str) and ref.startswith(_REF_PREFIX) else None


async def delete_provider_vault_row(
    provider_name: str,
    provider_dict: dict[str, Any],
    *,
    actor: str | None = None,
    db: AsyncSession | None = None,
) -> bool:
    """Phase 1 of a key delete: the SLM vault entry named by the entry's ``api_key_ref`` (audited).

    Never resolved from the provider's name. With *db* (the request's session) the delete commits or rolls
    back with the caller's save. A delete needs no key: it works even when the root key is unusable.
    Returns whether a vault entry or its staged value was removed.
    """
    ref = _valid_ref(provider_dict)
    removed = bool(ref) and await slm_vault.delete_secret(db, ref, actor=actor or slm_vault.SERVICE_ACTOR)
    if removed:
        logger.info("slm-vault: deleted LLM api_key for provider=%s", provider_name)
    return removed


async def _audit_dropped_copy(
    name: str, actor: str, *, db: AsyncSession | None, scheduled: bool, wrote_entry: bool
) -> None:
    """Audit a dropped earlier copy: ``delete-scheduled`` when its delete runs after the commit, else a ``delete``.

    A plain ``delete`` is written only when the vault wrote no entry of its own for this delete (*wrote_entry*).
    """
    if scheduled:
        await slm_vault.record_legacy_delete(
            name, actor, db=db, operation=slm_vault.OP_DELETE_SCHEDULED, store="main-backend"
        )
    elif wrote_entry:
        await slm_vault.record_legacy_delete(name, actor, db=db)


async def delete_provider_legacy_copy(
    provider_name: str,
    provider_dict: dict[str, Any],
    *,
    vault_row_removed: bool,
    actor: str | None = None,
    db: AsyncSession | None = None,
    deferred: list[uuid.UUID] | None = None,
) -> None:
    """Phase 2 of a key delete: the earlier main-backend copy and the inline value and references.

    *provider_dict* is edited in place so the caller persists it without them. The main-backend delete is an
    external call a rollback cannot undo. With *deferred* it is NOT made: the copy's id is appended and the caller
    records it durably with its own commit, then deletes after it (#23200), audited ``delete-scheduled`` here and
    ``delete`` when it runs. Without it the copy is deleted here (a 404 counts as removed). Leaving a copy would
    let the key resurrect through the fallback read (#10337). *db* is the session the caller's save commits in.
    """
    removed = bool(provider_dict.get(_SENSITIVE_FIELD))
    copy_id = vault_client.copy_id_or_none(provider_dict.get(_VAULT_ID_KEY), label=f"provider={provider_name}")
    scheduled = bool(copy_id) and deferred is not None
    if copy_id:
        if not vault_client.is_configured():  # a recorded copy that cannot be reached must not be dropped silently
            raise slm_vault.EarlierCopyUnreachable("a recorded backend copy cannot be removed: no credentials")
        if scheduled:
            deferred.append(copy_id)
        else:
            removed = await vault_client.delete_backend_copy(copy_id) or removed
    name, who = _valid_ref(provider_dict) or _vault_name(provider_name), actor or slm_vault.SERVICE_ACTOR
    await _audit_dropped_copy(name, who, db=db, scheduled=scheduled, wrote_entry=removed and not vault_row_removed)
    for field in _SECRET_REF_FIELDS:
        provider_dict.pop(field, None)


async def delete_provider_api_key(
    provider_name: str,
    provider_dict: dict[str, Any],
    *,
    actor: str | None = None,
    db: AsyncSession | None = None,
) -> None:
    """Delete every copy of a provider's api_key because an admin asked: same rule as an SSO delete.

    Exactly what the stored entry references and nothing else: the vault entry (``delete_provider_vault_row``)
    then the earlier copy and inline value (``delete_provider_legacy_copy``). Never resolved from the
    provider's name, so another row that shares it is never touched.
    """
    removed = await delete_provider_vault_row(provider_name, provider_dict, actor=actor, db=db)
    await delete_provider_legacy_copy(provider_name, provider_dict, vault_row_removed=removed, actor=actor, db=db)


# ---------------------------------------------------------------------------
# Client round-trip (#17826)
# ---------------------------------------------------------------------------

# Every field that locates or holds a stored api_key. None of them is sent to a
# client, and all of them are carried forward when a client sends no new key.
_SECRET_REF_FIELDS = (_SENSITIVE_FIELD, _VAULT_ID_KEY, "api_key_ref")
# What a client is told instead: whether a key is stored. Computed on every read, never persisted (#17858).
_KEY_SET_FIELD = "api_key_set"

# The display mask the settings API used to send (``sk-a...b3f2`` / ``****``).
# A tab loaded before #17826 still holds these in its state, and saving it must
# not write one into the vault as if it were a key.
_DISPLAY_MASK = re.compile(r"^(\*{4}|.{4}\.\.\..{4})$")
# ...and the canonical placeholder any redactor now emits (#19337): a client that round-trips a
# redacted value must not save it as the key either.
# The legacy spellings stay refused too: a client loaded before #19337 may still hold one.
_REDACTED_VALUES = frozenset({REDACTED_PLACEHOLDER, LOG_MASK, *LEGACY_PLACEHOLDERS})


class ProviderNameTooLong(ValueError):
    """A provider name whose vault entry name would not fit the vault's name column (a client error, not an outage)."""


class MaskedKeySubmitted(ValueError):
    """A submitted api_key is a display mask, not a key (#17826)."""


def public_provider_view(provider_dict: dict[str, Any]) -> dict[str, Any]:
    """A provider entry with every secret field omitted, for any client response.

    Omitted rather than masked: a value the client never receives cannot be
    written back, so a GET-then-PUT round-trip is a no-op for the stored key.
    ``api_key_set`` says whether a key is stored (#17858).
    """
    return {**_without_secrets(provider_dict), _KEY_SET_FIELD: has_stored_key(provider_dict)}


def _without_secrets(provider_dict: dict[str, Any]) -> dict[str, Any]:
    """The entry without its secret fields and without the computed ``api_key_set``."""
    return {k: v for k, v in provider_dict.items() if k not in (*_SECRET_REF_FIELDS, _KEY_SET_FIELD)}


async def merge_provider_secret(
    provider_name: str,
    incoming: dict[str, Any],
    stored: dict[str, Any] | None,
    *,
    actor: str | None = None,
    db: AsyncSession | None = None,
) -> dict[str, Any]:
    """Resolve a client-submitted provider entry against what is stored.

    No ``api_key`` submitted: the stored secret reference is carried forward unchanged -- the vault is
    not touched. A new key: sealed into the SLM vault, which rotates the entry of that name in place;
    the earlier backend copy's id is kept so a later delete can remove that copy. Raises
    :class:`MaskedKeySubmitted` for a display mask. *db* is the request's session (see :func:`store_provider_api_key`).
    """
    merged = _without_secrets(incoming)
    prior = {k: v for k, v in (stored or {}).items() if k in _SECRET_REF_FIELDS}
    new_key = incoming.get(_SENSITIVE_FIELD) or ""
    if not new_key:
        return {**merged, **prior}
    if _DISPLAY_MASK.fullmatch(new_key) or new_key in _REDACTED_VALUES:
        raise MaskedKeySubmitted(f"api_key for provider {provider_name!r} is a display mask; reload and re-enter it")
    earlier_copy = {k: v for k, v in prior.items() if k == _VAULT_ID_KEY}
    return await store_provider_api_key(
        provider_name, {**merged, **earlier_copy, _SENSITIVE_FIELD: new_key}, actor=actor, db=db
    )
