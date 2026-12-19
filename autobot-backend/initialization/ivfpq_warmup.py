# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Startup background task that builds the IVFPQ indexes off the request path (#23426).

The build used to run inside ``HybridVectorSearch.initialize``, i.e. inside the lazy NPU
engine build that a health probe triggered every poll, fetching every vector of every
large collection each time.  It now runs exactly once per process, here, after the
engine is up, with paged reads and a persisted result (``utils/ivfpq_startup.py``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

ATTEMPTS = env_int_clamped("AUTOBOT_IVFPQ_BUILD_ATTEMPTS", 3, min_v=1, max_v=10)
BACKOFF_S = env_int_clamped("AUTOBOT_IVFPQ_BUILD_BACKOFF_S", 30, min_v=1, max_v=3600)


async def _build_once() -> None:
    """Await the engine, then build the IVFPQ indexes of its hybrid search (if it has one); raise if any failed."""
    from npu_semantic_search import get_npu_search_engine  # noqa: PLC0415
    from utils.gpu_vector_search import FAISS_AVAILABLE  # noqa: PLC0415
    from utils.ivfpq_startup import build_ivfpq_indexes  # noqa: PLC0415

    engine = await get_npu_search_engine()
    if not FAISS_AVAILABLE or engine.hybrid_search is None or engine.hybrid_search.chromadb is None:
        logger.info("IVFPQ build skipped: no faiss or no hybrid search with a Chroma client")
        return
    failed = await build_ivfpq_indexes(engine.hybrid_search)
    if failed:
        raise RuntimeError(f"IVFPQ build failed for {len(failed)} collection(s): {', '.join(sorted(failed))}")


async def _run_ivfpq_build() -> None:
    """``_build_once`` with a bounded retry: a failed engine or collection build is logged, waited out, and tried again.

    Runs on its own task, so neither the attempts nor the waits block startup; the wait doubles each time, so
    it never tight-loops, and the last failure is raised for ``fire_and_forget`` to log.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return await _build_once()
        except Exception as exc:
            wait = BACKOFF_S * 2 ** (attempt - 1)
            logger.warning("IVFPQ build attempt %d/%d failed (%s: %s)", attempt, ATTEMPTS, type(exc).__name__, exc)
            if attempt == ATTEMPTS:
                raise
            await asyncio.sleep(wait)


def start_ivfpq_build(app: Any) -> None:
    """Schedule the IVFPQ build without blocking startup; the task is kept on ``app.state``."""
    app.state.ivfpq_build_task = fire_and_forget(_run_ivfpq_build(), name="ivfpq_build")
