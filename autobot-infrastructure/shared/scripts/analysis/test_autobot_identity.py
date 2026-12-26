#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Test AutoBot identity in knowledge base
"""

import asyncio
import logging
import sys
from pathlib import Path

# A backend tool (#18289): it deliberately drives backend internals. It puts the backend and the
# repository root (for `autobot_shared`) on its own path, so it runs from any directory with no
# PYTHONPATH; the backend's Python dependencies must be installed.
_REPO_ROOT = Path(__file__).resolve().parents[4]
for _root in (_REPO_ROOT / "autobot-backend", _REPO_ROOT):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def test_autobot_identity():
    """Test that AutoBot identity is properly indexed"""
    try:
        from knowledge_factory import get_knowledge_base_async, skip_legacy_adoption_in_this_process

        skip_legacy_adoption_in_this_process()
        kb = await get_knowledge_base_async()
        if kb is None:
            raise RuntimeError("Knowledge base unavailable: initialization failed or retry cooldown active")

        # Test searches for AutoBot identity
        queries = [
            "what is autobot",
            "autobot platform",
            "linux system administration",
            "autonomous AI assistant",
        ]

        for query in queries:
            logger.info(f"\n=== Testing query: '{query}' ===")
            results = await kb.search(query, top_k=3)
            logger.info(f"Results: {len(results)}")

            for i, result in enumerate(results):
                content_preview = result["content"][:150] + "..." if len(result["content"]) > 150 else result["content"]
                logger.info(f"Result {i+1}: {content_preview}")
                logger.info(f"Score: {result.get('score', 'N/A')}")

        # Check overall stats
        stats = await kb.get_stats()
        logger.info(f"\nKnowledge base stats: {stats}")

    except Exception as e:
        logger.error(f"Test failed: {e}")
        import traceback

        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(test_autobot_identity())
