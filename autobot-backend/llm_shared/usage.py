# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one reading of Ollama's token counts (#22123).

Ollama reports ``prompt_eval_count`` and ``eval_count`` on the body of a non-streamed reply and on the final
(``done``) chunk of a streamed one. Every reader maps them to the OpenAI-shaped ``usage`` dict through this module,
so a streamed and a non-streamed reply report the same shape.
"""

from __future__ import annotations

from typing import Any, Mapping


def ollama_usage(body: Mapping[str, Any]) -> dict[str, int] | None:
    """``usage`` for a reply body or final chunk; None when it reports neither count (nothing is invented)."""
    prompt, completion = body.get("prompt_eval_count"), body.get("eval_count")
    if prompt is None and completion is None:
        return None
    prompt_tokens, completion_tokens = int(prompt or 0), int(completion or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
