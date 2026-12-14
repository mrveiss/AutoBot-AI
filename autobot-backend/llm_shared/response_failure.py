# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One check for a failure the LLM layer RETURNED instead of raising (#22602).

``LLMService.chat`` and the providers' ``chat_completion`` report admission timeouts, fallback
exhaustion and over-budget refusals as ``LLMResponse(content="", error=...)``. A caller that reads
``.content`` first turns that failure into an empty answer (or an unrelated ``JSONDecodeError``),
so every caller asks :func:`response_failed` before it touches the content.

The one definition: the ECL cognifiers' copy (#21917) folded in here (#17312), so background
callers -- whose admission timeout comes back the same way -- ask the same question.
"""

from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def response_failed(response: Any, *, what: str) -> bool:
    """True (and logged at WARNING) when an LLM response carries an ``error``.

    ``LLMResponse.error`` is ``str | None`` (llm_shared/models.py) and every producer sets a
    string, so only a non-blank ``str`` is an error. ``what`` names the call site for the log
    line. A response without an ``error`` attribute, or one whose ``error`` is not a string (a
    ``MagicMock`` stand-in, a legacy client), counts as success.
    """
    error = getattr(response, "error", None)
    if not (isinstance(error, str) and error.strip()):
        return False
    logger.warning("%s: LLM call returned an error response: %s", what, error)
    return True
