# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The wiki entry's update time is timezone-aware, as its ``timestamptz`` column needs (#22933)."""

from datetime import timezone

from llc.models.agent_wiki import LLCAgentWikiEntry


def test_updated_at_is_set_to_an_aware_utc_time() -> None:
    onupdate = LLCAgentWikiEntry.__table__.c.updated_at.onupdate

    assert onupdate.arg(None).tzinfo is timezone.utc
