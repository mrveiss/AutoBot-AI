# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vertex AI pricing source (GH#9009).

Vertex AI pricing for Gemini and Claude models. Gemini rates mirror the
Google AI Studio pricing; Claude-on-Vertex rates mirror the direct Anthropic
pricing. Hardcoded baseline until Google/Anthropic publish machine-readable
Vertex-specific pricing endpoints.
"""

from __future__ import annotations

from autobot_shared.model_pricing import MODEL_PRICING_PER_1M_TOKENS
from autobot_shared.ssot_claude_models import CLAUDE_VERTEX_IDS
from llm_shared.pricing.sources import BaselinePricingSource

_PROVIDER = "vertexai"

# The canonical table is `autobot_shared.model_pricing.MODEL_PRICING_PER_1M_TOKENS`.
# This file carried no pointer to it at all, which is how a name-based search for
# the four sibling baselines missed an eighth pricing table (#15912). Agreement is
# enforced by `repo_tests/model_pricing_tables_agree_15912_test.py`, which
# discovers tables by shape rather than by name for exactly that reason.
# (model_id, input_per_1m_usd, output_per_1m_usd)
_BASELINE: list[tuple[str, float, float]] = [
    # Gemini — same rates as Google AI Studio on Vertex
    ("gemini-2.5-pro", 1.25, 5.00),
    ("gemini-2.5-flash", 0.075, 0.30),
    ("gemini-2.0-flash", 0.075, 0.30),
    ("gemini-1.5-pro", 1.25, 5.00),
    ("gemini-1.5-flash", 0.075, 0.30),
    # Claude on Vertex: the current family, same rates as the canonical table (#22309)
    *(
        (vertex_id, MODEL_PRICING_PER_1M_TOKENS[model]["input"], MODEL_PRICING_PER_1M_TOKENS[model]["output"])
        for model, vertex_id in CLAUDE_VERTEX_IDS.items()
    ),
]


class VertexAIPricingSource(BaselinePricingSource):
    provider = _PROVIDER
    _PROVIDER = _PROVIDER
    _BASELINE = _BASELINE
