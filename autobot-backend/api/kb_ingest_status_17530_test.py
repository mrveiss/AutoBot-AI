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


def _split(status, stored, total, reused):
    ids = [f"d{i}" for i in range(stored)]
    return {
        "status": status,
        "fact_id": "d0",
        "fact_ids": ids,
        "duplicate_chunks": list(enumerate(ids[:reused])),
        "chunks_stored": stored,
        "chunks_total": total,
    }


@pytest.mark.asyncio
async def test_partial_is_returned_with_its_chunk_count() -> None:
    result = {"status": "partial", "fact_id": "d1", "chunks_stored": 3, "chunks_total": 9}
    assert await ingest_in_kb(_kb(result), "t", {}) == result
    note = mod.stored_fields(result, "Added")
    assert (note["status"], note["chunks_stored"], note["chunks_total"]) == ("partial", 3, 9)
    assert "3 of 9" in note["message"]
    assert "added" not in note["message"].lower()


@pytest.mark.parametrize(
    "result,counts,status",
    [
        ({"status": "success", "fact_id": "d1"}, (1, 1, 0), "success"),
        ({"status": "duplicate", "fact_id": "d1"}, (1, 1, 1), "duplicate"),
        (_split("success", 3, 3, reused=1), (3, 3, 1), "success"),
        (_split("success", 3, 3, reused=3), (3, 3, 3), "duplicate"),
        (
            _split("success", 3, 3, reused=0) | {"fact_ids": ["a", "b", "a"], "duplicate_chunks": [(2, "a")]},
            (3, 3, 0),
            "success",
        ),
        (_split("partial", 2, 3, reused=2), (3, 2, 2), "partial"),
        (_split("partial", 2, 3, reused=1), (3, 2, 1), "partial"),
    ],
)
def test_the_answer_counts_the_parts_and_calls_only_new_ones_added(result, counts, status) -> None:
    fields = mod.stored_fields(result, "Added")
    assert (fields["chunks_total"], fields["chunks_stored"], fields["reused_parts"]) == counts
    assert fields["status"] == status
    assert ("nothing new" in fields["message"].lower()) is (status == "partial" and counts[1] == counts[2])
    assert (fields["message"] == "Added") is (status == "success" and not counts[2])


def _part(stored: int, status: str = "partial") -> dict:
    return {"status": status, "fact_id": "d1", "document_id": "d1", "chunks_stored": stored, "chunks_total": 9}


@pytest.mark.asyncio
async def test_a_long_text_goes_on_until_all_of_it_is_stored() -> None:
    """The callers of the helper report only success, so a part must never pass for the whole (#24013)."""
    kb = MagicMock(add_document=AsyncMock(side_effect=[_part(3), _part(7), _part(9, "success")]))
    assert (await mod._store_fact_in_kb(kb, "t", {}))["fact_id"] == "d1"
    assert [call.kwargs for call in kb.add_document.await_args_list] == [{}, {"doc_id": "d1"}, {"doc_id": "d1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [_part(5), {"status": "error", "message": "store down"}])
async def test_a_text_that_stops_advancing_is_refused_with_its_count(last) -> None:
    kb = MagicMock(add_document=AsyncMock(side_effect=[_part(3), _part(5), last]))
    with pytest.raises(UploadRejection) as exc:
        await mod._store_fact_in_kb(kb, "t", {})
    assert exc.value.detail_code == UploadRejectionCode.INGEST_INCOMPLETE.value
    assert exc.value.detail_params == {"stored": 5, "total": 9}
    assert (exc.value.partial["status"], exc.value.partial["chunks_stored"]) == ("partial", 5)


@pytest.mark.asyncio
async def test_parts_found_in_a_later_round_below_the_earlier_one_are_not_called_already_stored() -> None:
    """A round that goes on checks what the one before it wrote; that is not content that was there before."""
    first = _split("partial", 2, 3, reused=1) | {"document_id": "d0"}
    ids = ["d0", "d1", "d0:chunk:2"]  # the last is the document's own id for the part where the first round stopped
    later = _split("success", 3, 3, reused=0) | {"document_id": "d0", "fact_ids": ids}
    later["duplicate_chunks"] = list(enumerate(ids))
    kb = MagicMock(add_document=AsyncMock(side_effect=[first, later]))
    fields = mod.stored_fields(await mod._store_fact_in_kb(kb, "t", {}), "Added")
    assert (fields["status"], fields["reused_parts"]) == ("success", 1)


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
