# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading a post-command interpretation out of the runtime's reply, and saying why it is empty (#21750).

An empty ``response`` used to pass through silently: the caller logged ``Interpretation complete, length: 0``
whether the model answered nothing, spent its output on ``thinking``, or the call failed under the guard.
"""

from __future__ import annotations

from typing import Any, Mapping

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def empty_reason(data: Mapping[str, Any], thinking_chars: int | None = None) -> str:
    """The runtime's own account of an empty answer: its error, done_reason, and the ``thinking`` it produced."""
    thinking = len(data.get("thinking") or "") if thinking_chars is None else thinking_chars
    return (
        f"error={data.get('error')!r} done_reason={data.get('done_reason')!r} "
        f"eval_count={data.get('eval_count')!r} thinking_chars={thinking}"
    )


def warn_if_empty(text: str, model: str, data: Mapping[str, Any], thinking_chars: int | None = None) -> str:
    """Return *text*; an empty one is logged as a warning with :func:`empty_reason`, never passed on as success."""
    if not text.strip():
        logger.warning(
            "[interpret_terminal_command] model %s returned an empty interpretation: %s",
            model,
            empty_reason(data, thinking_chars),
        )
    return text


def response_text(data: Mapping[str, Any], model: str) -> str:
    """The ``response`` field of a non-streaming ``/api/generate`` reply, warning when it is empty."""
    return warn_if_empty(data.get("response") or "", model, data)


def log_interpretation_length(text: str) -> None:
    """Log the finished interpretation; an empty one is a warning, not a completion (#21750)."""
    log = logger.info if text.strip() else logger.warning
    log("[interpret_terminal_command] Interpretation complete, length: %d", len(text))
