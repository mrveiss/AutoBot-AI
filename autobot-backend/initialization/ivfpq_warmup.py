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

from typing import Any

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def _run_ivfpq_build() -> None:
    """Await the engine, then build the IVFPQ indexes of its hybrid search (if it has one)."""
    from npu_semantic_search import get_npu_search_engine  # noqa: PLC0415
    from utils.gpu_vector_search import FAISS_AVAILABLE  # noqa: PLC0415
    from utils.ivfpq_startup import build_ivfpq_indexes  # noqa: PLC0415

    engine = await get_npu_search_engine()
    if not FAISS_AVAILABLE or engine.hybrid_search is None or engine.hybrid_search.chromadb is None:
        logger.info("IVFPQ build skipped: no faiss or no hybrid search with a Chroma client")
        return
    await build_ivfpq_indexes(engine.hybrid_search)


def start_ivfpq_build(app: Any) -> None:
    """Schedule the IVFPQ build without blocking startup; the task is kept on ``app.state``."""
    app.state.ivfpq_build_task = fire_and_forget(_run_ivfpq_build(), name="ivfpq_build")
