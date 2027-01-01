# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each segment of a recording is stored in its own words, however similar another one is (#23881)."""

import pytest

from tests.helpers._searchable_kb import searchable_kb
from transcriber.knowledge.kb_push import _store_documents


@pytest.mark.asyncio
async def test_two_similar_segments_of_a_recording_are_both_stored() -> None:
    said = ["[Ann, 00:01] Agreed.", "[Ann, 00:09] Agreed."]
    with searchable_kb() as kb:
        fact_ids, tally = await _store_documents(kb, [{"content": text, "metadata": {}} for text in said])
        assert tally == {"indexed": 2, "duplicate": 0, "failed": 0} and len(set(fact_ids)) == 2
        assert kb.found == sorted(said)
