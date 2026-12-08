# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A real in-memory vector collection holding one normal and one quarantined fact, both matching ``category=docs``."""

from __future__ import annotations

from autobot_shared.ssot_config import config
from knowledge.backends import InMemoryClient

NORMAL_FACT_ID = "ok"
QUARANTINED_FACT_ID = "bad"
SAME_VECTOR = [1.0, 0.0]  # identical for both facts: only the where clause tells them apart


def seeded_quarantine_collection(name: str):
    """The collection; the quarantined fact is marked by the one ``collection`` metadata key the filter reads."""
    collection = InMemoryClient().get_or_create_collection(name)
    collection.add(
        ids=[NORMAL_FACT_ID, QUARANTINED_FACT_ID],
        documents=["a normal docs fact", "a quarantined docs fact"],
        metadatas=[
            {"category": "docs", "collection": "main"},
            {"category": "docs", "collection": config.research_quarantine_collection},
        ],
        embeddings=[SAME_VECTOR, SAME_VECTOR],
    )
    return collection
