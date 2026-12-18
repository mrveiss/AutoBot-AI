# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a stored secret is still the one something was verified against, without decrypting it (#23307).

A secret's version is its ``updated_at``: rotating rewrites it and deleting removes the row. Anything that trusts a
fact derived from a secret (a verified Slack identity, a remote approval target bound to it) records the version it
saw and treats any other answer here as "no longer verified".
"""

from __future__ import annotations

import asyncio
from typing import Optional

from autobot_shared.logging_manager import get_logger
from knowledge.connectors.credential_store import ConnectorCredentialStore
from services.secrets_service import get_secrets_service

logger = get_logger(__name__)


async def secret_version(owner_id: str, secret_id: str) -> Optional[str]:
    """The secret's current version, or None when it is gone, expired, unowned or not *owner_id*'s."""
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
    return str(secret.get("updated_at") or "")


async def binding_holds(owner_id: str, secret_id: str, version: str) -> bool:
    """True only while the secret still exists, is still *owner_id*'s and has not been rotated since *version*."""
    current = await secret_version(owner_id, secret_id)
    return bool(version) and current == version
