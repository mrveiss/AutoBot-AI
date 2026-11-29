# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Blocking Redis reads behind the code-search index status (#20402).

Split from ``npu_code_search_agent.py``, which sits at its size ceiling.
"""

from typing import Any, Dict, Tuple


def fetch_index_status(redis_client: Any, scope: str, search_cache_prefix: str) -> Tuple[int, Dict[str, int], int]:
    """Return (indexed file count, per-language file counts, cached search count) for ONE source's scope."""
    file_keys = redis_client.keys(f"{scope}file:*")
    language_stats = {}
    for lang_key in redis_client.keys(f"{scope}lang:*"):
        key = lang_key.decode() if isinstance(lang_key, bytes) else lang_key
        language_stats[key.split(":")[-1]] = redis_client.scard(lang_key)
    cache_keys = redis_client.keys(f"{search_cache_prefix}*")
    return len(file_keys), language_stats, len(cache_keys)
