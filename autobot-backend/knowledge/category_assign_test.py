# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Assigning a category writes ``category_id`` only while the fact hash exists (#22239, follows #21984)."""

import pytest

from knowledge.category_keys import FACTS_KEY, QUARANTINED_KEY
from knowledge.category_quarantine import set_fact_category
from testkit.read_path_fakes_16665 import CategoryKB


@pytest.mark.asyncio
async def test_assigning_a_category_to_a_fact_with_no_hash_writes_nothing():
    kb = CategoryKB()

    await kb._assign_fact_to_category("gone", "cat1")

    assert "fact:gone" not in kb.redis().hashes
    assert FACTS_KEY.format("cat1") not in kb.redis().sets
    assert QUARANTINED_KEY.format("cat1") not in kb.redis().sets
    assert "category:cat1" not in kb.redis().hashes  # no fact_count movement either


@pytest.mark.asyncio
async def test_a_delete_between_the_assign_start_and_its_category_write_leaves_no_stub_and_no_set_entry():
    kb = CategoryKB()
    await kb.add_fact("f1", category_id=None)
    real_eval = kb.redis().eval

    async def delete_then_eval(script, numkeys, *args):
        kb.redis().hashes.pop("fact:f1")  # delete_fact's hash-take lands first
        return await real_eval(script, numkeys, *args)

    kb.redis().eval = delete_then_eval
    await kb._assign_fact_to_category("f1", "cat1")

    assert "fact:f1" not in kb.redis().hashes
    assert "f1" not in kb.redis().sets.get(FACTS_KEY.format("cat1"), set())
    assert "f1" not in kb.redis().sets.get(QUARANTINED_KEY.format("cat1"), set())


@pytest.mark.asyncio
async def test_assigning_to_an_existing_fact_still_writes_category_and_membership():
    kb = CategoryKB()
    await kb.add_fact("f1", category_id=None)

    assert await set_fact_category(kb.redis(), "f1", "cat1") is True
    await kb._assign_fact_to_category("f1", "cat1")

    assert kb.redis().hashes["fact:f1"][b"category_id"] == b"cat1"
    assert kb.redis().sets[FACTS_KEY.format("cat1")] == {"f1"}
