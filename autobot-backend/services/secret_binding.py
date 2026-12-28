# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a stored secret is still the one something was verified against, without decrypting it (#23307).

A secret's version is its SQLite ``updated_at`` plus the stamp of the vault copy the credential store would serve
instead (rotating through either store changes it; deleting removes the row). Anything that trusts a
fact derived from a secret (a verified Slack identity, a remote approval target bound to it) records the version it
saw and treats any other answer here as "no longer verified".
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Optional

from autobot_shared.logging_manager import get_logger

# Private on purpose: the one flag ``load`` obeys (credential_store is outside this PR's file set).
from knowledge.connectors.credential_store import ConnectorCredentialStore, _vault_read_enabled
from services.credential_read import served_vault_stamp
from services.credential_write import CONNECTOR_NAME_PREFIX, connector_secret_name
from services.secrets_service import get_secrets_service

logger = get_logger(__name__)


#: The connector id a Slack user-token entry is filed under is ``slack:<uuid>`` (the secrets page makes one per token).
_SLACK_CONNECTOR_KIND = "slack"
_CONNECTOR_NAME_SUFFIX = ":auth"


def is_slack_user_token_name(name: object) -> bool:
    """True only for the exact stored name of a Slack user-token entry: ``connector_secret_name("slack:<uuid>")``.

    Structured, never a substring test: the middle part must be ``slack:`` plus a canonical (lowercase, hyphenated)
    UUID, and the whole name must equal what the one name helper builds for it. ``connector:slackbot:...``,
    ``connector:slack:x:y``, ``connector:slack:not-a-uuid:auth`` and every other connector's entry are refused.
    """
    if not isinstance(name, str):
        return False
    if not (name.startswith(CONNECTOR_NAME_PREFIX) and name.endswith(_CONNECTOR_NAME_SUFFIX)):
        return False
    middle = name[len(CONNECTOR_NAME_PREFIX) : -len(_CONNECTOR_NAME_SUFFIX)]
    kind, separator, ident = middle.partition(":")
    try:
        canonical = str(uuid.UUID(ident)) == ident
    except ValueError:
        return False
    return kind == _SLACK_CONNECTOR_KIND and bool(separator) and canonical and connector_secret_name(middle) == name


async def _owned_secret_metadata(owner_id: str, secret_id: str) -> Optional[dict]:
    """The secret's metadata row (no value) when it exists and is *owner_id*'s, else None."""
    if not owner_id or not secret_id:
        return None
    secret = await asyncio.get_running_loop().run_in_executor(
        None, lambda: get_secrets_service().get_secret(secret_id=secret_id, include_value=False)
    )
    if secret is None:
        return None
    try:
        ConnectorCredentialStore._require_owner(secret, secret_id, owner_id)
    except PermissionError as exc:
        logger.warning("Secret %s is not owned by its caller: %s", secret_id, type(exc).__name__)
        return None
    return secret


async def _version_of(secret: dict, owner_id: str, secret_id: str) -> str:
    """``<sqlite updated_at>|<served vault stamp>``: changes when EITHER copy the credential store may serve does.

    The vault part is ``""`` when the vault-read flag is off or the vault copy is not the one served. A secret with
    no SQLite ``updated_at`` has no version at all (``""``), which callers refuse to bind to.
    """
    if not secret.get("updated_at"):
        return ""
    vault = await served_vault_stamp(secret_id, owner_id) if _vault_read_enabled() else ""
    return f"{secret['updated_at']}|{vault}"


async def secret_version(owner_id: str, secret_id: str) -> Optional[str]:
    """The secret's current version, or None when it is gone, expired, unowned or not *owner_id*'s."""
    secret = await _owned_secret_metadata(owner_id, secret_id)
    return None if secret is None else await _version_of(secret, owner_id, secret_id)


async def slack_token_version(owner_id: str, secret_id: str) -> Optional[str]:
    """:func:`secret_version`, but only for a Slack user-token entry; any other secret is None (a refusal)."""
    secret = await _owned_secret_metadata(owner_id, secret_id)
    if secret is None or not is_slack_user_token_name(secret.get("name")):
        return None
    return await _version_of(secret, owner_id, secret_id)


async def binding_holds(owner_id: str, secret_id: str, version: str) -> bool:
    """True only while the secret still exists, is still *owner_id*'s and has not been rotated since *version*."""
    current = await secret_version(owner_id, secret_id)
    return bool(version) and current == version
