# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fact named by id is read by the listing's read rule, wherever it sits in the listing (#23560)."""

import pytest

from api.knowledge_graph_facts import visible_facts_page
from knowledge.serving import SUPERSEDED_FIELD
from tests.fixtures.graph_buckets_fakes_20945 import ALICE, TENANT_A, ListingKB, fact


def _kb() -> ListingKB:
    """More facts than one page, then the ones under test past its end."""
    facts = [fact(f"f{number}", ALICE) for number in range(130)]
    superseded = fact("old", ALICE)
    superseded["metadata"][SUPERSEDED_FIELD] = True
    return ListingKB([*facts, fact("mine", ALICE), fact("theirs", "bob"), superseded])


async def _read(kb: ListingKB, fact_ids=None) -> list[str]:
    page = await visible_facts_page(kb, None, 100, 0, ALICE, TENANT_A, [], False, fact_ids=fact_ids)
    return [one["id"] for one in page.facts]


@pytest.mark.asyncio
async def test_a_fact_past_the_first_page_is_read_by_its_id() -> None:
    kb = _kb()

    assert "mine" not in await _read(kb)
    assert await _read(kb, ["mine"]) == ["mine"]


@pytest.mark.asyncio
async def test_an_unreadable_superseded_and_absent_id_answer_alike() -> None:
    assert await _read(_kb(), ["theirs", "old", "nothing-here", "f3"]) == ["f3"]
