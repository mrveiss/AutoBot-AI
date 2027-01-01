# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The metadata a workflow message is persisted with (#13424).

In flight, an ``execution_summary`` carries each tool's raw ``base64_image`` so the vision loop can read the
latest screenshot from ``execution_history``. The persisted copy does not need it: the screenshot is already
stored once, as the ``image_payload`` of its ``command_output`` message, and a second full-size copy only bloats
the session.
"""

from __future__ import annotations

from typing import Any

from chat_history.message_schema import COMPLETED_KEY
from type_defs.common import STREAMING_MESSAGE_TYPES

_SUMMARY_TYPE = "execution_summary"
_IMAGE_KEY = "base64_image"

#: ``metadata`` key of a stream item the turn queue admits past its bound, without waiting, because it closes the
#: turn (#23269): the message that says why the turn ends (a turn-ending ``error``, a stop after repeated calls, the
#: "no answer" text) and the closing proof message, which follows the stored turn.
#: One or two per turn. Never set it on answer text, tool errors or progress. It is stored with the message, where
#: nothing reads it.
TURN_FINAL_KEY = "turn_final"  # namespaced: "final" alone is a transcript flag in voice_stream


def persisted_metadata(message: Any) -> dict[str, Any] | None:
    """The history entry's metadata; a reply is also marked whole, as chunks are only sent live (#24478)."""
    metadata = _without_raw_screenshots(message)
    if message.type in STREAMING_MESSAGE_TYPES:
        return {**(metadata or {}), COMPLETED_KEY: True}
    return metadata


def _without_raw_screenshots(message: Any) -> dict[str, Any] | None:
    """``message.metadata`` for the history entry; an execution summary's copy has no raw screenshots.

    The message itself is never mutated: the in-flight summary still feeds the vision loop.
    """
    metadata = message.metadata
    if message.type != _SUMMARY_TYPE or not metadata:
        return metadata
    results = metadata.get("execution_results")
    if not isinstance(results, list):
        return metadata
    stripped = [{k: v for k, v in r.items() if k != _IMAGE_KEY} if isinstance(r, dict) else r for r in results]
    return {**metadata, "execution_results": stripped}
