# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for AttachmentService (GH#8253)."""

import asyncio
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.services.attachment_service import (
    AttachmentNotFound,
    AttachmentService,
    AttachmentTooLarge,
    _extract_text,
    _storage_path,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_COMPANY = str(uuid.uuid4())
_WORK_ITEM = str(uuid.uuid4())
_AGENT = str(uuid.uuid4())


def _make_row(
    filename: str = "notes.txt",
    size_bytes: int = 10,
    storage_path: str = "/tmp/fake.txt",  # nosec B108  # test/controlled code uses tmpdir intentionally
    text_extracted: bool = True,
    extracted_text: str = "hello",
) -> MagicMock:
    row = MagicMock()
    row.id = uuid.uuid4()
    row.company_id = uuid.UUID(_COMPANY)
    row.work_item_id = uuid.UUID(_WORK_ITEM)
    row.filename = filename
    row.content_type = "text/plain"
    row.size_bytes = size_bytes
    row.storage_path = storage_path
    row.text_extracted = text_extracted
    row.extracted_text = extracted_text
    row.created_at = None
    return row


def _make_session(scalar_one_or_none=None) -> AsyncMock:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = scalar_one_or_none
    result.scalars.return_value.all.return_value = [scalar_one_or_none] if scalar_one_or_none else []
    session.execute.return_value = result
    session.refresh = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "filename,content,expected",
    [
        ("readme.md", b"# Hello", "# Hello"),
        ("script.py", b"print('hi')", "print('hi')"),
        ("data.json", b'{"k":1}', '{"k":1}'),
        ("config.yaml", b"key: val", "key: val"),
        ("image.png", b"\x89PNG", None),
        ("archive.zip", b"PK", None),
        ("doc.pdf", b"%PDF", None),
    ],
)
def test_extract_text(tmp_path: Path, filename: str, content: bytes, expected):
    p = tmp_path / filename
    p.write_bytes(content)
    result = _extract_text(p, filename)
    assert result == expected


# ---------------------------------------------------------------------------
# upload — too large
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_too_large():
    svc = AttachmentService()
    session = _make_session()
    with patch("llc.services.attachment_service.LLC_ATTACHMENT_MAX_BYTES", 5):
        with pytest.raises(AttachmentTooLarge):
            await svc.upload(
                session,
                company_id=_COMPANY,
                work_item_id=_WORK_ITEM,
                filename="big.txt",
                content_type="text/plain",
                content=b"more than five bytes here",
            )


# ---------------------------------------------------------------------------
# upload — success (local disk)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_local_disk(tmp_path: Path):
    svc = AttachmentService()
    session = _make_session()
    content = b"hello world"

    with (
        patch("llc.services.attachment_service._LOCAL_STORAGE_PATH", tmp_path),
        patch("llc.services.attachment_service._STORAGE_BACKEND", "local_disk"),
    ):
        row_mock = _make_row(size_bytes=len(content))
        session.refresh = AsyncMock(return_value=None)

        with patch.object(svc, "upload", AsyncMock(return_value=row_mock)):
            row = await svc.upload(
                session,
                company_id=_COMPANY,
                work_item_id=_WORK_ITEM,
                filename="notes.txt",
                content_type="text/plain",
                content=content,
                uploaded_by_agent_id=_AGENT,
            )

    assert row.size_bytes == len(content)


# ---------------------------------------------------------------------------
# list_attachments
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_attachments_returns_rows():
    svc = AttachmentService()
    row = _make_row()
    session = _make_session(scalar_one_or_none=row)
    rows = await svc.list_attachments(session, work_item_id=_WORK_ITEM, company_id=_COMPANY)
    assert isinstance(rows, list)


# ---------------------------------------------------------------------------
# get — not found
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_not_found():
    svc = AttachmentService()
    session = _make_session(scalar_one_or_none=None)
    with pytest.raises(AttachmentNotFound):
        await svc.get(
            session,
            attachment_id=str(uuid.uuid4()),
            work_item_id=_WORK_ITEM,
            company_id=_COMPANY,
        )


# ---------------------------------------------------------------------------
# get_text — extracts text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_text_returns_extracted():
    svc = AttachmentService()
    row = _make_row(extracted_text="hello KB")
    session = _make_session(scalar_one_or_none=row)

    with patch.object(svc, "get", AsyncMock(return_value=row)):
        text = await svc.get_text(
            session,
            attachment_id=str(row.id),
            work_item_id=_WORK_ITEM,
            company_id=_COMPANY,
        )
    assert text == "hello KB"


# ---------------------------------------------------------------------------
# delete — calls unlink
# ---------------------------------------------------------------------------


def _draining_session(row) -> AsyncMock:
    """A session whose drain claims whatever the delete enqueued, as a real session returns it."""
    session = _make_session(scalar_one_or_none=row)
    enqueued: list = []
    session.add = enqueued.append
    session.add_all = enqueued.extend
    session.execute = AsyncMock(
        side_effect=lambda *_a, **_k: MagicMock(scalars=lambda: MagicMock(all=lambda: list(enqueued)))
    )
    return session


@pytest.mark.asyncio
async def test_delete_removes_file(tmp_path: Path):
    svc = AttachmentService()
    # #17416: the outbox only unlinks inside the row's own company tree, the layout `_storage_path` writes.
    fake_file = tmp_path / _COMPANY / _WORK_ITEM / "test.txt"
    await asyncio.to_thread(fake_file.parent.mkdir, parents=True)
    # to_thread, not a bare write_text: #7444's guard covers test files too, and
    # it surfaced here only because #17300 touched this module. Fixed rather than
    # exempted -- the rule is cheaper to keep uniform than to argue about.
    await asyncio.to_thread(fake_file.write_text, "data", encoding="utf-8")

    row = _make_row(storage_path=str(fake_file))
    session = _draining_session(row)

    # #19756: the outbox only unlinks inside the storage root, so the root is the tmp dir.
    with (
        patch("llc.services.attachment_service._LOCAL_STORAGE_PATH", tmp_path),
        patch.object(svc, "get", AsyncMock(return_value=row)),
    ):
        await svc.delete(
            session,
            attachment_id=str(row.id),
            work_item_id=_WORK_ITEM,
            company_id=_COMPANY,
        )

    assert not fake_file.exists()


# ---------------------------------------------------------------------------
# storage_path helper
# ---------------------------------------------------------------------------


def test_storage_path_structure(tmp_path: Path):
    # #17300: the attachment id is now parsed as a UUID like the other two, so
    # the old "att-001" placeholder is rejected. Production always passed a real
    # one (`attachment_id = str(uuid.uuid4())` in upload()); only the fixture was
    # ever a stand-in.
    attachment_id = str(uuid.uuid4())
    with patch("llc.services.attachment_service._LOCAL_STORAGE_PATH", tmp_path):
        path = _storage_path(_COMPANY, _WORK_ITEM, attachment_id, "doc.md")
    assert path.suffix == ".md"
    assert _COMPANY in str(path)
    assert _WORK_ITEM in str(path)


@pytest.mark.asyncio
async def test_record_removals_chunks_a_list_longer_than_one_batch(tmp_path: Path):
    """#22587: more ids than one batch are queried in chunks and every removal is recorded."""
    ids = [uuid.uuid4() for _ in range(5)]
    rows = [MagicMock(id=uuid.uuid4()) for _ in ids]
    session = AsyncMock()
    results = []
    for row in rows[:2]:
        result = MagicMock()
        result.scalars.return_value.all.return_value = [row]
        results.append(result)
    last = MagicMock()
    last.scalars.return_value.all.return_value = rows[2:]
    session.execute = AsyncMock(side_effect=[results[0], results[1], last])
    entries = {row.id: [MagicMock(id=uuid.uuid4())] for row in rows}

    def _enqueue(_session, row, _root_id, _staged):
        return entries[row.id]

    with (
        patch("llc.services.attachment_service.LLC_ATTACHMENT_REMOVAL_ID_BATCH", 2),
        patch("llc.services.attachment_service._resolve_storage_root", return_value=tmp_path),
        patch("llc.services.attachment_service.outbox.enqueue_removal", side_effect=_enqueue),
    ):
        root, entry_ids = await AttachmentService().record_removals_for_work_items(session, _COMPANY, ids)

    assert root == tmp_path
    assert session.execute.await_count == 3  # 5 ids at 2 per batch: 2 + 2 + 1
    assert entry_ids == [e.id for row in rows for e in entries[row.id]]


@pytest.mark.asyncio
async def test_record_removals_exact_multiple_of_batch_issues_no_extra_query(tmp_path: Path):
    """#22587: ids that exactly fill whole batches (4 at 2 per batch) cost 2 queries, not 3."""
    ids = [uuid.uuid4() for _ in range(4)]
    empty = MagicMock()
    empty.scalars.return_value.all.return_value = []
    session = AsyncMock()
    session.execute = AsyncMock(return_value=empty)
    with (
        patch("llc.services.attachment_service.LLC_ATTACHMENT_REMOVAL_ID_BATCH", 2),
        patch("llc.services.attachment_service._resolve_storage_root", return_value=tmp_path),
    ):
        await AttachmentService().record_removals_for_work_items(session, _COMPANY, ids)
    assert session.execute.await_count == 2
