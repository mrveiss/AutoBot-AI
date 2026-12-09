# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's calls to the SLM's legacy-email routes (#18395, #17038).

Same channel as the person copy: the SLM client's session and URL decision, the internal service key, and the
egress guard. The listing is read only. The rewrite is called only by the post-approval executor, after a human
approved the proposal in the main app's queue. Ids and counts cross this boundary, never an email.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from aiohttp import ClientTimeout

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.user_management.legacy_email_scan import EmailScan
from services.slm_client import SLMClient, get_slm_client
from user_management.services.person_link_service import require_internal_key

logger = get_logger(__name__)

LIST_PATH = "/api/internal/legacy-emails"
REWRITE_PATH = "/api/internal/legacy-emails/rewrite"
SLM_CALL_TIMEOUT_S = env_int_clamped("AUTOBOT_USER_EMAIL_SLM_TIMEOUT_S", 60, min_v=5, max_v=600)


@asynccontextmanager
async def _slm() -> AsyncIterator[SLMClient]:
    """The running client, or a short-lived unconnected one where none runs (a Celery worker)."""
    client = get_slm_client()
    if client is not None:
        yield client
        return
    own = SLMClient(slm_url=config.slm_url)
    try:
        yield own
    finally:
        await own.disconnect()


async def _request(method: str, path: str, consequence: str, **kwargs: object) -> dict | list:
    key = require_internal_key(consequence)
    async with _slm() as client:
        session = await client._get_session()
        url = client._rest_url(path)
        await assert_egress_policy(url)
        async with session.request(
            method,
            url,
            headers={"X-Internal-API-Key": key},
            allow_redirects=False,
            timeout=ClientTimeout(total=SLM_CALL_TIMEOUT_S),
            **kwargs,
        ) as response:
            response.raise_for_status()
            return await response.json()


async def fetch_slm_scan() -> EmailScan | None:
    """The SLM users' scan (ids only), or None when the SLM cannot be read. A failure is logged, never raised."""
    try:
        rows = await _request("GET", LIST_PATH, "the SLM's legacy emails cannot be listed")
        scan = EmailScan()
        for row in rows:
            row_id = uuid.UUID(row["id"])
            if row["needs_normalising"]:
                scan.fixable[row_id] = ""  # the SLM keeps the email; only the id and the fact cross
            if row.get("collision_group") is not None:
                scan.collisions.add(row_id)
                scan.groups[row_id] = row["collision_group"]
        return scan
    except Exception as exc:
        logger.warning("SLM legacy-email listing failed: %s; SLM users left out of the proposal", type(exc).__name__)
        return None


async def request_slm_rewrite(user_ids: list[uuid.UUID], approval_id: uuid.UUID) -> dict:
    """Ask the SLM to rewrite *user_ids*. Raises on any failure; the caller records it. Call only after approval."""
    payload = {"approval_id": str(approval_id), "user_ids": [str(i) for i in user_ids]}
    result = await _request("POST", REWRITE_PATH, "the SLM's emails cannot be rewritten", json=payload)
    return dict(result)


__all__ = ["fetch_slm_scan", "request_slm_rewrite"]
