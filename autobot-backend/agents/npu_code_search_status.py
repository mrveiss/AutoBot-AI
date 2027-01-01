# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Non-blocking Redis reads behind the code-search index status (#20402).

Split from ``npu_code_search_agent.py``, which sits at its size ceiling.
"""

from typing import Any, Dict, Tuple

from agents.npu_code_search_store import file_key_pattern, language_key_pattern
from autobot_shared.redis_scan import count_keys, scan_keys
from autobot_shared.redis_utils import decode_redis_value


async def fetch_index_status(
    redis_client: Any, scope: str, search_cache_prefix: str
) -> Tuple[int, Dict[str, int], int]:
    """Return (indexed file count, per-language file counts, cached search count) for ONE source's scope.

    ``redis_client`` is the async client; every key walk is a SCAN, never ``KEYS``.
    """
    file_count = await count_keys(redis_client, file_key_pattern(scope))
    language_stats = {}
    for lang_key in await scan_keys(redis_client, language_key_pattern(scope)):
        key = decode_redis_value(lang_key)
        language_stats[key.split(":")[-1]] = await redis_client.scard(lang_key)
    cache_count = await count_keys(redis_client, f"{search_cache_prefix}*")
    return file_count, language_stats, cache_count
