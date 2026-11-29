# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Move one legacy ``system_secrets`` row into the SLM vault, only after a human approved it (#22630, #17038).

Two steps, both through the backend's one approval queue (``autobot_shared.slm_credential_actions``):

1. ``propose_migration`` asks the queue to propose the move. The proposal names the key and never a value.
2. After a human approved it, an SLM admin runs ``apply_migration``: the backend verifies the approval is a
   human's, for this key, and unused, and spends it; only then is the value copied, inside the SLM, into
   its own vault (the migrate audit entry carries the key name and actor). The legacy row is kept.

Nothing in the SLM copies a stored credential any other way, and the backend never receives a value.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared import node_proxy
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import PROPOSAL_PATH, SLM_SECRET_MIGRATE, claim_path, outcome_path
from config import settings
from services import slm_vault
from services.system_secrets_vault import migrate_key_to_vault

logger = get_logger(__name__)


class MigrationRefused(Exception):
    """The migration may not proceed; ``status_code`` is what the route answers."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def _post(path: str, body: dict[str, Any]) -> httpx.Response:
    """POST *body* to the backend's approval queue with the internal key; ``MigrationRefused`` if unreachable."""
    base_url = node_proxy.resolve_node_url(settings.authority_base_url)
    if not base_url or not node_proxy.internal_api_key():
        raise MigrationRefused(503, "the backend's approval queue cannot be reached: its URL or key is unset")
    url = f"{base_url}{path}"
    try:
        await assert_egress_policy(url)  # #17576: the backend's address comes from config, still checked
        async with node_proxy.node_client() as client:
            return await client.post(url, json=body, headers=node_proxy.internal_headers())
    except EgressBlockedError as exc:
        raise MigrationRefused(503, "the backend's address is refused by the egress policy") from exc
    except httpx.HTTPError as exc:
        reason = node_proxy.classify_transport_error(exc).reason
        raise MigrationRefused(503, f"the backend's approval queue could not be reached ({reason})") from exc


def _body(key: str) -> dict[str, Any]:
    return {"action": SLM_SECRET_MIGRATE.name, "node_id": key}


async def propose_migration(key: str) -> dict[str, Any]:
    """Ask the approval queue to propose moving *key*; returns ``approval_id``, ``status`` and ``created``."""
    response = await _post(PROPOSAL_PATH, _body(key))
    if response.status_code == 422:
        raise MigrationRefused(422, "this key name cannot be proposed for migration")
    if response.status_code not in (200, 201):
        raise MigrationRefused(503, f"the approval queue answered HTTP {response.status_code}")
    return response.json()


async def _claim(approval_id: uuid.UUID, key: str) -> None:
    """Have the backend verify the approval is a human's, for this key, and unused -- and spend it."""
    response = await _post(claim_path(str(approval_id)), _body(key))
    if response.status_code != 200:
        raise MigrationRefused(
            403 if response.status_code == 403 else 503, "the approval does not authorize this migration"
        )


async def _report(approval_id: uuid.UUID, key: str, applied: bool, detail: str) -> None:
    """Tell the queue how it went, for the approval's audit trail; best-effort, the copy stands either way."""
    body = {**_body(key), "result": "applied" if applied else "apply_failed", "detail": detail}
    try:
        await _post(outcome_path(str(approval_id)), body)
    except MigrationRefused as exc:
        logger.error("Migration outcome for approval %s was not reported: %s", approval_id, exc.reason)


async def apply_migration(db: AsyncSession, key: str, approval_id: uuid.UUID, actor: str) -> bool:
    """Claim *approval_id*, then copy *key*'s legacy row into the SLM vault; ``False`` when nothing was left to copy.

    Raises ``MigrationRefused``. The caller commits. A copy that fails after the claim is reported as
    ``apply_failed`` and needs a new approval: a spent approval is never reused.
    """
    if not slm_vault.root_key_usable():
        raise MigrationRefused(503, "the SLM vault is not configured")
    if await slm_vault.has_secret(db, key):
        raise MigrationRefused(409, "the key is already in the SLM vault")
    await _claim(approval_id, key)
    try:
        copied = await migrate_key_to_vault(db, key, actor=actor)
    except Exception as exc:
        await db.rollback()
        await _report(approval_id, key, False, type(exc).__name__)
        raise MigrationRefused(500, "the copy failed after the approval was spent; propose it again") from exc
    await _report(approval_id, key, True, "copied" if copied else "nothing to copy")
    return copied
