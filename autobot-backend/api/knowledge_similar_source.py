# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Source-document read authorisation for the similar-documents route (#18751).

The one place the similar-documents route calls the canonical admin-aware fact read
(``authorize_fact_read``), so the KB admin-read guard allows this module alone and not the
whole suggestions router (``repo_tests/kb_admin_read_bypass_guard_test.py``).
"""

from fastapi import HTTPException
from redis.exceptions import RedisError

from autobot_shared.logging_manager import get_logger
from knowledge.search_filters import authorize_fact_read

logger = get_logger(__name__)


async def authorize_similar_source(kb, document_id: str, current_user) -> dict:
    """authorize_fact_read, with a store outage as a 503 instead of an unhandled error (#18751, #22373)."""
    try:
        return await authorize_fact_read(kb, document_id, current_user)
    except RedisError:
        logger.error("Similar documents: knowledge store unreachable", exc_info=True)
        raise HTTPException(status_code=503, detail="Knowledge base not available")
