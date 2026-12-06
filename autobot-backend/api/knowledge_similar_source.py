# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Source-document read authorisation for the similar-documents route (#18751).

The one place the similar-documents route calls the canonical admin-aware fact read
(``authorize_fact_read``), so the KB admin-read guard allows this module alone and not the
whole suggestions router (``repo_tests/kb_admin_read_bypass_guard_test.py``).
"""

import asyncio

from fastapi import HTTPException

from autobot_shared.logging_manager import get_logger
from knowledge.search_filters import authorize_fact_read

logger = get_logger(__name__)


async def require_store_reachable(redis_client) -> None:
    """503 unless the knowledge store answers a ping (#18751)."""
    try:
        await asyncio.to_thread(redis_client.ping)
    except Exception:
        logger.error("Similar documents: knowledge store unreachable", exc_info=True)
        raise HTTPException(status_code=503, detail="Knowledge base not available")


async def authorize_similar_source(kb, document_id: str, current_user) -> dict:
    """authorize_fact_read, but 503 instead of 404 when the 404 is really a Redis outage (#18751).

    ``kb.get_fact`` swallows a Redis error and returns None, which reads as "absent"; a 404 is
    re-checked against the store so an outage is not reported as an unknown document. When the
    store answers, the read is retried once: the 404 may predate the store's recovery.
    Refs #22373 (remove the ping and the retry once get_fact raises a typed error).
    """
    try:
        return await authorize_fact_read(kb, document_id, current_user)
    except HTTPException as exc:
        redis_client = getattr(kb, "redis_client", None)
        if exc.status_code != 404 or redis_client is None:
            raise
        await require_store_reachable(redis_client)
        return await authorize_fact_read(kb, document_id, current_user)
