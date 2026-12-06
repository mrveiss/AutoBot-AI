# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ephemeral LLC API key one heartbeat run holds, and the wait it must outlive."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from user_management.database import get_async_session_factory

from ..exceptions import RunKeyIssueFailed
from ..services.api_key import ApiKeyService

logger = get_logger(__name__)

ADAPTER_MAX_WAIT_SECONDS = env_float("LLC_ADAPTER_MAX_WAIT_SECONDS", 7200.0)
_RUN_KEY_TTL_MARGIN_SECONDS = 600.0


def _run_key_ttl(configured: float, max_wait: float) -> float:
    """The key's lifetime: a shorter configured value would expire the key mid-run, so it never wins."""
    return max(configured, max_wait + _RUN_KEY_TTL_MARGIN_SECONDS)


# Ephemeral run-key TTL backstop — must exceed the max wait so a key never
# expires mid-run; revocation still happens promptly when the run finishes.
_RUN_KEY_TTL_SECONDS = _run_key_ttl(env_float("LLC_RUN_KEY_TTL_SECONDS", 0.0), ADAPTER_MAX_WAIT_SECONDS)


async def issue_run_key(agent_id: str, company_id: str) -> tuple[Any, Optional[str]]:
    """Issue an ephemeral run-scoped LLC API key. Returns (record, plaintext).

    Raises :class:`RunKeyIssueFailed` when the key cannot be issued: an agent dispatched
    without its key cannot call the Agent API, so the run fails visibly (#20149) instead of
    running keyless. The cause is logged here and chained, not put in the exception text.
    """
    factory = get_async_session_factory()
    try:
        async with factory() as session:
            record, raw = await ApiKeyService().issue_key(
                session,
                agent_id=agent_id,
                company_id=company_id,
                name=f"heartbeat-{agent_id}-{uuid.uuid4().hex[:8]}",
                expires_at=datetime.now(tz=timezone.utc) + timedelta(seconds=_RUN_KEY_TTL_SECONDS),
                audited=False,
            )
        return record, raw
    except Exception as exc:
        logger.exception("Failed to issue ephemeral heartbeat key for agent %s", agent_id)
        raise RunKeyIssueFailed(agent_id) from exc


async def revoke_run_key(agent_id: str, key_id: uuid.UUID, company_id: Optional[str] = None) -> None:
    """Revoke an ephemeral run-scoped key, company-scoped (#13771, #15930). Unaudited: plumbing, no feed row."""
    factory = get_async_session_factory()
    try:
        async with factory() as session:
            await ApiKeyService().revoke_key(
                session, agent_id=agent_id, key_id=key_id, company_id=company_id, audited=False
            )
    except Exception:
        logger.exception("Failed to revoke ephemeral heartbeat key %s for agent %s", key_id, agent_id)
