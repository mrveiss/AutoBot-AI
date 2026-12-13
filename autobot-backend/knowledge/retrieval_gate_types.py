# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Retrieval-gate value types: the gold directory, ``GoldQuery`` and ``RetrievalOutput``.

Split out of ``retrieval_gate.py`` so ``retrieval_gate_fixture.py`` (which builds these) and the
gate (which registers the fixture retriever) no longer import each other (#17586).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Mapping, Optional

#: Directory holding versioned gold sets (fixture_<bucket>.jsonl shipped; live_<bucket>.jsonl owner-curated).
RETRIEVAL_GATE_GOLD_DIR = os.getenv("AUTOBOT_RETRIEVAL_GATE_GOLD_DIR") or os.path.join(
    os.path.dirname(__file__), "benchmarks", "gold"
)


@dataclass(frozen=True)
class GoldQuery:
    """One labelled query. ``gold`` maps doc id -> graded gain."""

    id: str
    query: str
    bucket: str
    gold: Mapping[str, float]


@dataclass
class RetrievalOutput:
    """What a retriever returns for one query under one toggle set."""

    ranked_ids: List[str]
    chunks: List[str] = field(default_factory=list)
    answer: Optional[str] = None
