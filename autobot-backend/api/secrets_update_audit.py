# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The secret name the ``attempted`` UPDATE audit row carries (#23047).

A value-only rotate names nothing in its request, so the intent record used to be written with an empty
name while the ``completed`` record carried the real one. The name is resolved from whichever store holds
the secret *before* the write, by metadata-only reads: nothing is decrypted and no access event is recorded
(``list_secrets`` returns no encrypted value; the connector read is one by-id SELECT of name and owner,
``services/secrets_name_lookup.py``; the vault read is a plain ``Secret.name`` select).

Rule: the ``attempted`` row carries the secret's stored name as it is before the write; the ``completed``
row carries the name after the write, so the two differ only when the request itself renames the secret.
A lookup that fails never blocks or changes the update: it falls back to the request's name, else empty.
A secret the caller's chat scope hides is not in the legacy listing, so its update is refused as before.

The lookups are injected, so this module never imports the route module.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from api.secrets_audit import secret_name_of
from api.secrets_system_vault import system_vault_secret_name
from autobot_shared.logging_manager import get_logger
from services.secrets_name_lookup import secret_name_and_owner
from services.secrets_service import get_secrets_service

logger = get_logger(__name__)

ListLegacy = Callable[[str | None], list[dict]]  # SecretsManager.list_secrets: metadata only, chat-scoped
VaultName = Callable[[str], Awaitable[str | None]]
ConnectorName = Callable[[str, str], Awaitable[str | None]]


def update_outcome_for(exc: HTTPException) -> tuple[str, str]:
    """The (result, reason) a refused rotating UPDATE is recorded as (#22190).

    Not the delete mapping: a 409 on an update is a conflict, not "has dependents". 404 is ``failed``/``not_found``,
    a 5xx refusal of the store is ``denied`` for the 503 (nothing was changed) and ``failed`` for any other 5xx, and
    every other refusal is ``denied``.
    """
    code = exc.status_code
    if code == 404:
        return "failed", "not_found"
    if code == 409:
        return "denied", "conflict"
    if code == 503:
        return "denied", "http_503"
    return ("failed" if code >= 500 else "denied"), f"http_{code}"


def _connector_name_sync(secret_id: str, owner_id: str) -> str | None:
    found = secret_name_and_owner(get_secrets_service(), secret_id)  # one by-id SELECT, no access event
    return found[0] or None if found and found[1] == owner_id else None


async def owned_connector_secret_name(secret_id: str, owner_id: str) -> str | None:
    """The stored name of a connector-bridged secret *owner_id* owns (the owner check the update path applies)."""
    return await asyncio.to_thread(_connector_name_sync, secret_id, owner_id)


async def _stored_name(
    secret_id: str,
    request: Any,
    chat_id: str | None,
    owner_id: str,
    list_legacy: ListLegacy,
    vault: VaultName,
    connector: ConnectorName,
) -> str:
    """The stored name from the legacy file store, else the SYSTEM vault, else the connector store; '' if none."""
    for item in await asyncio.to_thread(list_legacy, chat_id):
        if isinstance(item, dict) and item.get("id") == secret_id:
            return secret_name_of(item)
    if vault_name := await vault(secret_id):
        return vault_name
    if request.credentials:
        return await connector(secret_id, owner_id) or ""
    return ""


async def attempted_secret_name(
    secret_id: str,
    request: Any,
    chat_id: str | None,
    owner_id: str,
    list_legacy: ListLegacy,
    vault: VaultName = system_vault_secret_name,
    connector: ConnectorName = owned_connector_secret_name,
) -> str:
    """The name for the ``attempted`` UPDATE row: the stored name, else the request's, else empty."""
    try:
        name = await _stored_name(secret_id, request, chat_id, owner_id, list_legacy, vault, connector)
    except Exception as exc:  # noqa: BLE001 -- an audit-name lookup never changes the update's outcome
        logger.warning("update audit: could not resolve the secret name (%s)", type(exc).__name__)
        name = ""
    return name or request.name or ""
