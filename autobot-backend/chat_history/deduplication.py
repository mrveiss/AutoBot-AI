# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Chat History Deduplication Mixin - Message deduplication logic.

Provides deduplication of streaming and duplicate messages:
- Streaming message consolidation (Issue #259)
- User message deduplication
- Time-window based grouping (``chat_history.partial_copies``)
"""

from typing import Any, Dict, List

from chat_history.message_times import timestamp_sort_key
from chat_history.partial_copies import without_partial_copies, without_repeated_saves

# Performance optimization: O(1) lookup for streaming message types (Issue #326)
STREAMING_TYPES = frozenset(["llm_response", "llm_response_chunk", "response"])


def _is_streaming_type(msg: Dict[str, Any]) -> bool:
    """Check if message is a streaming type (Issue #315 - extracted)."""
    return msg.get("messageType", msg.get("type", "default")) in STREAMING_TYPES


class DeduplicationMixin:
    """
    Mixin providing message deduplication for chat history.

    This mixin is stateless and doesn't require any base class attributes.
    """

    def _dedupe_streaming_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Deduplicate messages to fix Issue #259.

        Handles two types of duplicates, by the rules of ``chat_history.partial_copies``:
        1. STREAMING: Multiple accumulated states of one reply
           - Drops a state that a longer one of the same 2-minute window continues
        2. USER MESSAGES: Duplicate saves from backend + frontend
           - Keeps the first; the same words sent again later are kept (#24478)

        Args:
            messages: List of message dicts

        Returns:
            Deduplicated message list
        """
        if not messages:
            return messages

        ordered = sorted(messages, key=timestamp_sort_key)  # #21846: old and new timestamp formats order together
        # In time order, so that a message stored late still keeps the replies around it apart (#24478)
        return without_partial_copies(without_repeated_saves(ordered), _is_streaming_type)
