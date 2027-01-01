# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An amended memory starts from its whole text and cannot be lost on the way (#18167)."""

from unittest.mock import AsyncMock

import pytest

from memory.amendable import AMEND_MAX_CHARS, listed_text
from memory.verbatim_store import VerbatimStore


def test_a_long_memory_is_edited_from_its_whole_text_not_the_preview():
    stored = "word " * 100

    fields = listed_text(stored, stored)

    assert fields["content"] == stored[:300]
    assert fields["editable_content"] == stored


def test_a_working_memory_offers_its_content_field_not_the_whole_record():
    fields = listed_text({"user_id": "u-1", "content": "note"}, "note")

    assert fields == {"content": "note", "editable_content": "note"}


@pytest.mark.parametrize("stored", [None, "", {"nested": 1}, "x" * (AMEND_MAX_CHARS + 1)])
def test_no_edit_is_offered_where_an_amend_cannot_keep_the_text(stored):
    assert listed_text("record", stored)["editable_content"] is None


@pytest.mark.asyncio
async def test_a_failed_amend_never_deletes_the_old_text():
    collection = AsyncMock()
    collection.update.side_effect = RuntimeError("write refused")
    store = VerbatimStore()
    store._get_collection = AsyncMock(return_value=collection)
    store._deindex_symbolic = AsyncMock()

    with pytest.raises(RuntimeError):
        await store.replace_text("chunk-1", "new", {"user_id": "u-1"})

    collection.delete.assert_not_called()
    collection.add.assert_not_called()
