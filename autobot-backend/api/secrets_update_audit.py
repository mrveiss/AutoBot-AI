# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The secret name the ``attempted`` UPDATE audit row carries (#23047).

A value-only rotate names nothing in its request, so the intent record used to be written with an empty
name while the ``completed`` record carried the real one. The name is resolved from whichever store holds
the secret *before* the write, using the lookups the update path already uses.

Rule: the ``attempted`` row carries the secret's stored name as it is before the write; the ``completed``
row carries the name after the write, so the two differ only when the request itself renames the secret.
A lookup that fails never blocks or changes the update: it falls back to the request's name, else empty.
"""

from __future__ import annotations

import asyncio
from typing import Any

from api.secrets_audit import secret_name_of
from api.secrets_system_vault import system_vault_secret_name
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def _stored_name(secret_id: str, request: Any, chat_id: str | None, owner_id: str) -> str:
    """The stored name from the legacy file store, else the SYSTEM vault, else the connector store; '' if none."""
    from api import secrets as routes  # late: the route module imports this one

    legacy = await asyncio.to_thread(routes.secrets_manager.get_secret, secret_id, chat_id)
    if isinstance(legacy, dict) and legacy:
        return secret_name_of(legacy)
    if vault_name := await system_vault_secret_name(secret_id):
        return vault_name
    if request.credentials:
        return secret_name_of(await routes._get_connector_bridged_secret(secret_id, owner_id))
    return ""


async def attempted_secret_name(secret_id: str, request: Any, chat_id: str | None, owner_id: str) -> str:
    """The name for the ``attempted`` UPDATE row: the stored name, else the request's, else empty."""
    try:
        name = await _stored_name(secret_id, request, chat_id, owner_id)
    except Exception as exc:  # noqa: BLE001 -- an audit-name lookup never changes the update's outcome
        logger.warning("update audit: could not resolve the secret name (%s)", type(exc).__name__)
        name = ""
    return name or request.name or ""
