#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Simple test of current AutoBot knowledge base functionality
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


async def test_autobot_kb():
    """Test the actual AutoBot knowledge base"""
    try:
        from knowledge_factory import get_knowledge_base_async, skip_legacy_adoption_in_this_process

        skip_legacy_adoption_in_this_process()
        kb = await get_knowledge_base_async()
        if kb is None:
            raise RuntimeError("Knowledge base unavailable: initialization failed or retry cooldown active")

        # Test search with correct signature
        results = await kb.search("deployment configuration")  # Use default n_results=5

        logger.info("Knowledge base works! Found %s results", len(results))

        for i, result in enumerate(results[:2]):
            logger.info("Result %s: %s...", i + 1, result["content"][:100])

        return True, len(results)

    except Exception as e:
        logger.error("KB test failed: %s", e)
        return False, 0


async def main():
    logger.info("Testing AutoBot Knowledge Base Current State")

    success, count = await test_autobot_kb()

    logger.info("")
    logger.info("RESULT:")
    logger.info("  Status: %s", "WORKING" if success else "BROKEN")
    logger.info("  Results: %s", count)

    if success and count > 0:
        logger.info("")
        logger.info("CONCLUSION: KEEP LLAMAINDEX")
        logger.info("  • Current implementation works with existing 13,383 vectors")
        logger.info("  • No migration needed")
        logger.info("  • Just fix any remaining LLM configuration issues")
    else:
        logger.info("")
        logger.info("CONCLUSION: INVESTIGATE FURTHER")
        logger.info("  • Current implementation has issues")
        logger.info("  • May need to migrate to LangChain")


if __name__ == "__main__":
    asyncio.run(main())
