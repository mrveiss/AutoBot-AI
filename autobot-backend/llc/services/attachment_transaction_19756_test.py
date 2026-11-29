# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attachment upload follows its database transaction (#19756): stage, commit, publish."""

import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from llc.models.attachment_deletion import LLCAttachmentFileDeletion
from llc.services.attachment_service import AttachmentNotFound, AttachmentService
from llc.services.attachment_test_support_19756 import (  # noqa: F401
    _COMPANY,
    _ITEM,
    _age,
    _published,
    _read,
    _staged,
    _upload,
    _uploaded,
    attachment_root,
)
from testkit.fake_async_session import FakeAsyncSession, FakeResult


@pytest.mark.asyncio
async def test_a_failed_commit_leaves_no_file_at_the_final_path(root):
    session = FakeAsyncSession(commit_error=RuntimeError("commit failed"))
    with pytest.raises(RuntimeError, match="commit failed"):
        await _upload(session)
    assert _published(root) == []


@pytest.mark.asyncio
async def test_a_failed_commit_keeps_the_staged_bytes_for_the_sweep_to_settle(root):
    """A raising commit does not prove the row is absent, so the bytes are not unlinked blind."""
    session = FakeAsyncSession(commit_error=RuntimeError("commit failed"))
    with pytest.raises(RuntimeError):
        await _upload(session)
    assert len(_staged(root)) == 1


@pytest.mark.asyncio
async def test_the_final_path_is_empty_when_the_commit_runs(root):
    """Order, not outcome: nothing is published before the row is durable."""
    seen: list[tuple[list[Path], list[Path]]] = []

    def at_commit(_n: int):
        seen.append((_published(root), _staged(root)))

    session = FakeAsyncSession(commit_error=at_commit)
    row = await _upload(session)
    assert seen[0][0] == [] and len(seen[0][1]) == 1  # the first commit is the row; the second ends the publish lock
    assert [Path(row.storage_path)] == _published(root)
    assert _staged(root) == []


@pytest.mark.asyncio
async def test_upload_stores_the_sha256_of_the_content(root):
    row = await _upload(FakeAsyncSession(), content=b"\x00binary\xff", filename="blob.bin")
    assert row.sha256 == hashlib.sha256(b"\x00binary\xff").hexdigest()
    assert _read(Path(row.storage_path)) == b"\x00binary\xff"


@pytest.mark.asyncio
async def test_a_publish_failure_after_commit_is_loud_readable_and_repaired_by_the_sweep(root, caplog):
    session = FakeAsyncSession()
    with patch("llc.services.attachment_files.os.replace", side_effect=OSError("disk full")):
        row = await _upload(session)
    assert session.commits == 2 and not Path(row.storage_path).exists()
    assert any("committed but publishing" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)

    service = AttachmentService()
    got, content = await service.download(
        FakeAsyncSession(results=[FakeResult([row])]),
        attachment_id=str(row.id),
        work_item_id=_ITEM,
        company_id=_COMPANY,
    )
    assert content == b"hello"  # served from the staged copy, not a silent 404

    _age(_staged(root)[0])
    counts = await service.sweep_staging(FakeAsyncSession(results=[FakeResult([row])]))
    assert counts["published"] == 1 and _read(Path(row.storage_path)) == b"hello" and _staged(root) == []


@pytest.mark.asyncio
async def test_a_missing_file_with_nothing_staged_is_still_not_found(root):
    row = await _upload(FakeAsyncSession())
    Path(row.storage_path).unlink()
    with pytest.raises(AttachmentNotFound):
        await AttachmentService().download(
            FakeAsyncSession(results=[FakeResult([row])]),
            attachment_id=str(row.id),
            work_item_id=_ITEM,
            company_id=_COMPANY,
        )


def test_the_sweep_is_scheduled_with_an_env_backed_interval():
    """celery_app is stubbed under pytest (see celery_beat_registration_test.py), so read the source."""
    from testkit.beat_schedule import beat_schedule_entries

    entry = beat_schedule_entries()["llc-attachment-file-sweep"]
    assert entry["task"] == "llc.scheduler.attachment_file_sweep.run_attachment_file_sweep"
    assert entry["schedule"] == "timedelta(seconds=LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS)"


def test_the_task_is_registered_on_the_scheduler_package():
    import llc.scheduler as scheduler
    from llc.scheduler.attachment_file_sweep import run_attachment_file_sweep

    assert scheduler.run_attachment_file_sweep is run_attachment_file_sweep


def test_module_constants_agree_with_the_registry_defaults_and_floors():
    """Defaults live in code and in the registry; this ties the two homes together (#19756)."""
    import autobot_shared.env_registry_llc  # noqa: F401
    from autobot_shared import env_registry
    from llc import storage_root as sr

    pairs = {
        "AUTOBOT_LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS": (sr.LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS, 300),
        "AUTOBOT_LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS": (sr.LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS, 30),
        "AUTOBOT_LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS": (sr.LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS, 1),
        "AUTOBOT_LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS": (sr.LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS, 30),
    }
    for name, (value, floor) in pairs.items():
        spec = env_registry.REGISTRY[name]
        assert spec.range == (floor, None), name
        assert value == spec.default, name


@pytest.mark.asyncio
async def test_deleting_a_work_item_records_one_removal_per_attachment_before_its_commit(root):
    """#20160: the cascade drops the rows, so each file's removal is enqueued in the item's own transaction."""
    rows = [await _uploaded(root), await _uploaded(root)]
    paths = [Path(r.storage_path) for r in rows]
    session = FakeAsyncSession(results=[FakeResult(rows)])
    service = AttachmentService()

    served_root, entry_ids = await service.record_removals_for_work_item(
        session, work_item_id=_ITEM, company_id=_COMPANY
    )

    entries = [o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)]
    assert served_root == root and session.commits == 0  # nothing committed: it rides the item's delete
    assert sorted(e.storage_path for e in entries) == sorted(str(p) for p in paths)
    assert {e.attachment_id for e in entries} == {r.id for r in rows}
    assert sorted(entry_ids) == sorted(e.id for e in entries)
    assert all(p.exists() for p in paths)  # unlinked only after the commit, by the drain


@pytest.mark.asyncio
async def test_deleting_an_item_deletes_it_commits_once_and_unlinks_the_files(root):
    """#20160: the item delete, the outbox rows and one commit; the files go after the commit."""
    from types import SimpleNamespace

    row = await _uploaded(root)
    item = SimpleNamespace(id=row.work_item_id, company_id=row.company_id)
    session = FakeAsyncSession(
        results=[
            FakeResult([row]),
            lambda _stmt: [o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)],
        ]
    )
    dropped: list = []

    async def record_delete(instance):
        dropped.append(instance)

    session.delete = record_delete  # the item is a stand-in, not a persisted row
    await AttachmentService().delete_work_item(session, item)
    assert dropped[0] is item and session.commits >= 2  # the item's commit, then the drain's
    assert not Path(row.storage_path).exists()


@pytest.mark.asyncio
async def test_the_item_delete_commits_exactly_once_before_the_drain(root):
    """#20160: the drain sees exactly one commit; the removals and the item delete share it."""
    from types import SimpleNamespace

    row = await _uploaded(root)
    item = SimpleNamespace(id=row.work_item_id, company_id=row.company_id)
    session = FakeAsyncSession(results=[FakeResult([row])])
    seen: list[int] = []

    async def record_delete(_instance):
        return None

    async def spy(_session, _root, entry_ids):
        seen.append(session.commits)

    session.delete = record_delete
    with patch.object(AttachmentService, "_drain_after_delete", new=AsyncMock(side_effect=spy)):
        await AttachmentService().delete_work_item(session, item)
    assert seen == [1]
    assert [o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)]


@pytest.mark.asyncio
async def test_a_failed_item_commit_does_not_drain_or_unlink(root):
    """#20160: a commit that raises leaves the files for the outbox; the drain never runs."""
    from types import SimpleNamespace

    row = await _uploaded(root)
    item = SimpleNamespace(id=row.work_item_id, company_id=row.company_id)
    session = FakeAsyncSession(results=[FakeResult([row])], commit_error=RuntimeError("commit failed"))

    async def record_delete(_instance):
        return None

    session.delete = record_delete
    service = AttachmentService()
    with patch.object(AttachmentService, "_drain_after_delete") as drain:
        with pytest.raises(RuntimeError, match="commit failed"):
            await service.delete_work_item(session, item)
    drain.assert_not_called()
    assert Path(row.storage_path).exists()
