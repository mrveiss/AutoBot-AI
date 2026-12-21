# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Generic ``system_secrets`` -> secrets-vault bridge (#10088 Task 6a, #22630).

The legacy fallback reads below use the same client/pattern as ``user_management.services.sso_secrets`` (#10153,
PR #10498): the SLM Manager reaches the System vault over HTTP via
``vault_client`` (HMAC / X-Internal-API-Key auth), never a direct import —
the vault lives in a different service (autobot-backend) with its own DB.

Unlike SSO secrets (one JSONB config column per provider to cache the vault
UUID), ``SystemSecret`` rows are flat ``key -> encrypted_value`` pairs with no
spare column to stash a vault id, so lookups always resolve by **name**
(``vault_list()`` filtered by ``name == key``) rather than a cached UUID.

Read ordering is VAULT-FIRST (#22630)
--------------------------------------
The canonical store is the SLM's own vault (``services.slm_vault``); the owner decided on 2026-11-29
that the SLM keeps its secrets in a vault it owns and the main backend never holds one. Reads go to
that vault first and fall back to the legacy ``system_secrets`` row, then to a copy the earlier
mirror left in the main backend's System vault, until each key is migrated. Writes go to the SLM
vault only (``api/secrets.py``). A legacy row moves into the SLM vault only through a human-approved
proposal (``services.slm_secret_migration``, #17038); nothing here copies or deletes one on its own.

Irreducible keys are never migrated
------------------------------------
``autobot_internal_api_key`` is the credential ``vault_client`` itself uses
to authenticate every call in this module (X-Internal-API-Key). Storing it
*inside* the vault it unlocks is the exact confused-deputy cycle the #10088
Appendix's "auth-bootstrap" classification exists to prevent — it is
irreducible and MUST stay in ``system_secrets`` (or, per the Appendix, an
env file) regardless of vault availability. ``sso:provider:*`` keys are
written by ``user_management.services.sso_secrets`` straight to the SLM vault when the provider is
saved; a legacy ``sso:provider:*`` row moves through the same approved migration as any other key, under
the SSO type and category (an already-saved entry of that name is skipped, never overwritten).

Never log a secret value. Never expose one in an exception message.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.slm_credential_actions import SLM_SECRET_REMOTE_COPY_REMOVE
from services import slm_vault
from user_management.services import vault_client
from user_management.services.sso_secret_names import SSO_SECRET_TYPE

logger = logging.getLogger(__name__)


#: Auth-bootstrap credential — gates access to the vault this module talks to.
#: Migrating it would create a confused-deputy cycle; see module docstring.
IRREDUCIBLE_KEYS: frozenset[str] = frozenset({"autobot_internal_api_key"})  # nosec B105  # key name, not a credential

#: SSO provider secrets are named ``sso:provider:<id>:<field>``; they are migrated under the SSO type.
_SSO_KEY_PREFIX = "sso:provider:"

#: Vault secret-type label for system_secrets rows imported by this module.
_SECRET_TYPE = "system-secret"  # nosec B105  # type label, not a credential
SECRET_TYPE = _SECRET_TYPE  # the label the SLM vault entries of this store carry


def is_migratable(key: str) -> bool:
    """True when *key* is eligible to move into the SLM vault: everything but the auth-bootstrap key (#10088)."""
    return key not in IRREDUCIBLE_KEYS


def _vault_kind(key: str) -> tuple[str, str]:
    """The SLM vault ``(secret_type, category)`` a migrated *key* is stored under."""
    if key.startswith(_SSO_KEY_PREFIX):
        return SSO_SECRET_TYPE, "sso"
    return _SECRET_TYPE, "system"


async def _legacy_get(session: AsyncSession, key: str) -> str | None:
    """Read+decrypt a legacy ``system_secrets`` row; ``None`` if absent."""
    from models.database import SystemSecret
    from services.encryption import decrypt_data

    result = await session.execute(select(SystemSecret).where(SystemSecret.key == key))
    row = result.scalar_one_or_none()
    if row is None:
        return None
    return decrypt_data(row.encrypted_value)


async def _find_vault_entries_by_name(name: str) -> list[dict]:
    """Every System vault entry named *name*; ``VaultClientError`` when the listing cannot be read.

    A failed listing is NOT an empty one: a caller that took it for "no copy" would serve a 404 for a
    readable secret or report a delete as done while the copy stays (#22630).

    The vault namespace is FLAT and shared: `provider_key_vault` stores LLM
    provider credentials under plain names like ``OPENAI_API_KEY`` with
    ``secret_type="api_key"``. A name match alone therefore does not mean the
    entry is ours, so callers that write must check the type (#14759).
    """

    try:
        entries = await vault_client.vault_list()
    except vault_client.VaultSecretNotFound as exc:
        # a 404 on the COLLECTION is not "no such secret": it never established whether a copy exists
        raise vault_client.VaultClientError("the vault listing was not found") from exc
    return [e for e in entries if e.get("name") == name]


async def _find_vault_id_by_name(name: str, *, expected_type: str | None = None) -> uuid.UUID | None:
    """Id of the entry named *name*, optionally restricted to one secret type.

    A malformed listing row is skipped; an unreadable listing raises ``VaultClientError``.
    """
    for entry in await _find_vault_entries_by_name(name):
        if expected_type is not None and entry.get("type") != expected_type:
            continue
        try:
            return uuid.UUID(entry["id"])
        except (KeyError, ValueError, TypeError, AttributeError):
            # uuid.UUID raises AttributeError on an int/list and TypeError on None,
            # neither of which is a ValueError — a non-string id would otherwise
            # propagate past db.commit() as a 500 from a best-effort lookup.
            # The name is deliberately NOT logged here: CodeQL traces it from a
            # secret source into this sink (py/clear-text-logging-sensitive-data).
            # The entry's type is a label rather than a credential, and it is the
            # more useful diagnostic anyway — the callers already log which key
            # the operation was for.
            logger.warning(
                "system-secrets-vault: skipping a vault entry with a malformed id (type=%s)",
                entry.get("type"),
            )
            continue
    return None


async def _slm_vault_get(session: AsyncSession, key: str) -> str | None:
    """The key's value in the SLM's own vault, or ``None`` (not there, or the vault is not configured)."""
    if key in IRREDUCIBLE_KEYS:
        return None  # the auth-bootstrap key stays in system_secrets
    if not await slm_vault.readable_or_refuse(session, key):  # raises when an entry exists the key cannot open
        return None
    return await slm_vault.get_secret(session, key)


async def retrieve_secret(session: AsyncSession, key: str) -> str | None:
    """Return the plaintext value of *key*: the SLM vault first, then the legacy fallbacks (see module docstring).

    A key not yet migrated is read from its legacy ``system_secrets`` row, and one the earlier mirror
    left only in the main backend's System vault from there. Resolved on every call, so a rotation in the
    SLM vault is served at once. Returns ``None`` when the key exists nowhere; raises ``SlmVaultError`` when a
    copy exists but cannot be read (including a failed read of the main backend's System vault copy), never
    ``None``, so a caller cannot take an unreadable secret for an absent one (#22630).
    """
    vault_value = await _slm_vault_get(session, key)
    if vault_value is not None:
        return vault_value

    legacy_value = await _legacy_get(session, key)
    if legacy_value is not None:
        return legacy_value

    if key in IRREDUCIBLE_KEYS:
        return None  # never consult the vault for the auth-bootstrap key
    return await _fallback_vault_read(session, key)


async def _find_tombstone(session: AsyncSession, key: str):
    """The tombstone row of *key*, or ``None``."""
    from models.backend_copy_tombstone import BackendCopyTombstone

    result = await session.execute(select(BackendCopyTombstone).where(BackendCopyTombstone.key == key))
    return result.scalar_one_or_none()


def _new_tombstone(key: str, actor: str | None):
    from models.backend_copy_tombstone import BackendCopyTombstone

    return BackendCopyTombstone(key=key, actor=actor)


async def record_backend_copy_tombstone(session: AsyncSession, key: str, actor: str | None) -> None:
    """Add *key*'s tombstone to *session*'s transaction; the caller's commit makes it durable (never commits here).

    Written by a delete that could not look for the main-backend copy (``delete_vault_copy`` returned ``True``), in
    the delete's own transaction, so the delete and the tombstone commit together or not at all. It is never
    cleared on a later write of the key: ``retrieve_secret`` serves the SLM vault first, so the new value wins
    and the fallback read the tombstone blocks is not reached. Only a human-approved removal of the copy
    (#17038) makes the tombstone moot; nothing here deletes the copy.
    """
    if await _find_tombstone(session, key) is None:  # recording a key already tombstoned is a no-op
        session.add(_new_tombstone(key, actor))


async def _fallback_vault_read(session: AsyncSession, key: str) -> str | None:
    """*key*'s copy in the main backend's System vault; ``SlmVaultError`` when it exists but cannot be read.

    ``None`` without consulting the backend for a tombstoned key: its delete could not look for the copy, so
    the copy is never served, even once credentials are restored (#23199).
    """
    if await _find_tombstone(session, key) is not None:
        return None

    if not vault_client.is_configured():
        return None

    try:
        vault_id = await _find_vault_id_by_name(key, expected_type=_SECRET_TYPE)
        if vault_id is None:
            return None
        return await vault_client.vault_read(vault_id)
    except vault_client.VaultSecretNotFound:
        return None
    except vault_client.VaultClientError as exc:
        # The key is NOT logged: _find_vault_id_by_name withholds the same value as a CodeQL-traced
        # secret source. The caller knows which key it asked for; the exception type is the diagnostic.
        # A copy that exists but cannot be read is a REFUSAL, never "not found": the caller must not treat
        # it as an absent secret and render it blank (#22630).
        logger.warning("system-secrets-vault: read failed (%s)", type(exc).__name__)
        raise slm_vault.SlmVaultError(f"the fallback vault read failed ({type(exc).__name__})") from exc


async def delete_vault_copy(key: str) -> bool:
    """Delete *key*'s earlier main-backend copy, if any; raises ``VaultClientError`` when it cannot be removed.

    Returns ``True`` when no copy could be LOOKED for because this node holds no backend credentials: one may
    remain, and the caller must record that and propose its removal to a human (#23199, #17038). ``False`` when
    the backend was consulted (a copy was removed, or none exists) or the key never has one.

    Called whenever the legacy row is deleted (``api/secrets.py``) so a
    revoked/deleted secret can never resurrect through the vault-fallback
    read path in :func:`retrieve_secret` — mirrors
    ``SSOSecretsManager.delete_secrets`` deleting both copies (#10153).
    """
    if key in IRREDUCIBLE_KEYS:
        return False  # never touches the vault for the auth-bootstrap key

    if not vault_client.is_configured():
        return True
    # an SSO key's earlier copy carries the SSO type, not the system one (#22630)
    vault_id = await _find_vault_id_by_name(key, expected_type=_vault_kind(key)[0])
    if vault_id is not None and await vault_client.delete_backend_copy(vault_id):
        logger.info("system-secrets-vault: deleted vault copy key=%s", key)
    return False


#: The approval action that asks a person to acknowledge a possible main-vault copy of a deleted secret (#23199).
#: Key NAMES only, never a value; both services read it from ``autobot_shared.slm_credential_actions``.
REMOTE_COPY_REMOVE_ACTION = SLM_SECRET_REMOTE_COPY_REMOVE.name


async def propose_remote_copy_removal(key: str) -> dict:
    """Ask the backend's approval queue to propose that a human removes *key*'s possible main-vault copy.

    The SLM never deletes the remote copy itself (#17038). Returns ``approval_id``, ``status`` and ``created``;
    raises ``ApprovalRefused`` when the queue cannot be reached or refuses the proposal.
    """
    # Local: the approval client builds its HTTP stack from config at import, which this module's unit tests lack.
    from autobot_shared.slm_credential_actions import PROPOSAL_PATH, batch_id
    from services.slm_approval_client import ApprovalRefused, post_to_queue

    body = {"action": REMOTE_COPY_REMOVE_ACTION, "node_id": batch_id([key]), "keys": [key]}
    response = await post_to_queue(PROPOSAL_PATH, body)
    if response.status_code not in (200, 201):
        raise ApprovalRefused(503, f"the approval queue answered HTTP {response.status_code}")
    return response.json()


async def mirror_secret_to_vault(key: str, plaintext: str, *, actor: str | None = None) -> bool:
    """Write a SLM-generated secret into the SLM vault (a service writer; never raises).

    For the secrets the SLM generates itself (``generated_system_secrets``, the API-key pepper), which
    also keep their legacy row. Create-only: an entry already in the vault (an admin's update that landed between
    the legacy commit and this call) is left as is and ``False`` returned. An admin's write goes through
    ``api/secrets.py`` straight to the vault and fails loudly; this one is best-effort because the
    legacy row it accompanies is still readable.
    The auth-bootstrap key and SSO provider fields are never written here.
    """
    if not is_migratable(key) or key.startswith(_SSO_KEY_PREFIX):
        return False
    if not slm_vault.root_key_usable():
        return False
    try:
        await slm_vault.set_secret(
            None,
            key,
            plaintext,
            secret_type=_SECRET_TYPE,
            actor=actor or slm_vault.SERVICE_ACTOR,
            create_only=True,
        )
    except slm_vault.SlmVaultEntryExists:
        return False  # an administrator's value landed first; the generated one never replaces it
    except slm_vault.SlmVaultError as exc:
        logger.error("system-secrets-vault: write to the SLM vault failed key=%s: %s", key, type(exc).__name__)
        return False
    return True


async def _create_in_vault(session: AsyncSession, key: str, plaintext: str, actor: str | None) -> bool:
    """Create *key*'s vault entry from its legacy value, never replacing one: ``False`` when it already exists."""
    secret_type, category = _vault_kind(key)
    try:
        await slm_vault.set_secret(
            session,
            key,
            plaintext,
            secret_type=secret_type,
            category=category,
            actor=actor or slm_vault.SERVICE_ACTOR,
            operation=slm_vault.OP_MIGRATE,
            create_only=True,  # a value written after the caller's absence check is newer
        )
    except slm_vault.SlmVaultEntryExists:
        return False
    return True


async def migrate_key_to_vault(session: AsyncSession, key: str, *, actor: str | None = None) -> bool:
    """Copy one ``system_secrets`` row into the SLM vault (idempotent). ONLY the approved path calls this.

    ``services.slm_secret_migration`` does, after the backend verified a human approved the proposal and
    spent it (#17038). Returns ``True`` when a vault write happened, ``False`` when the key is ineligible,
    absent from the legacy table, already in the vault, or the vault is not configured. Never deletes the
    legacy row.
    """
    if not is_migratable(key):
        return False
    if not slm_vault.root_key_usable() or await slm_vault.has_secret(session, key):
        return False
    plaintext = await _legacy_get(session, key)
    if plaintext is None:
        return False
    if not await _create_in_vault(session, key, plaintext, actor):
        return False
    logger.info("system-secrets-vault: migrated key=%s", key)
    return True
