# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``_store_fact_in_kb`` reports what ``add_document`` actually did (#17530)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import knowledge as mod
from knowledge.kb_ingest_result import ingest_in_kb
from knowledge.upload_rejections import UploadRejection, UploadRejectionCode


def _kb(result):
    return MagicMock(add_document=AsyncMock(return_value=result))


@pytest.mark.asyncio
async def test_partial_is_returned_with_its_chunk_count() -> None:
    result = {"status": "partial", "fact_id": "d1", "chunks_stored": 3, "chunks_total": 9}
    assert await ingest_in_kb(_kb(result), "t", {}) == result
    note = mod.partial_note(result)
    assert (note["status"], note["chunks_stored"], note["chunks_total"]) == ("partial", 3, 9)
    assert "3 of 9" in note["message"]
    assert mod.partial_note({"status": "success"}) == {}


def _part(stored: int, status: str = "partial") -> dict:
    return {"status": status, "fact_id": "d1", "document_id": "d1", "chunks_stored": stored, "chunks_total": 9}


@pytest.mark.asyncio
async def test_a_long_text_goes_on_until_all_of_it_is_stored() -> None:
    """The callers of the helper report only success, so a part must never pass for the whole (#24013)."""
    kb = MagicMock(add_document=AsyncMock(side_effect=[_part(3), _part(7), _part(9, "success")]))
    assert await mod._store_fact_in_kb(kb, "t", {}) == "d1"
    assert [call.kwargs for call in kb.add_document.await_args_list] == [{}, {"doc_id": "d1"}, {"doc_id": "d1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [_part(5), {"status": "error", "message": "store down"}])
async def test_a_text_that_stops_advancing_is_refused_with_its_count(last) -> None:
    kb = MagicMock(add_document=AsyncMock(side_effect=[_part(3), _part(5), last]))
    with pytest.raises(UploadRejection) as exc:
        await mod._store_fact_in_kb(kb, "t", {})
    assert exc.value.detail_code == UploadRejectionCode.INGEST_INCOMPLETE.value
    assert exc.value.detail_params == {"stored": 5, "total": 9}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result,code,http",
    [
        ({"status": "error", "message": "boom"}, UploadRejectionCode.INGEST_FAILED, 500),
        ({"status": "timeout"}, UploadRejectionCode.INGEST_TIMEOUT, 504),
        ({"status": "success", "fact_id": None}, UploadRejectionCode.INGEST_FAILED, 500),
    ],
)
async def test_error_and_timeout_are_rejected_not_reported_stored(result, code, http) -> None:
    with pytest.raises(UploadRejection) as exc:
        await mod._store_fact_in_kb(_kb(result), "t", {})
    assert (exc.value.detail_code, exc.value.status_code) == (code.value, http)
