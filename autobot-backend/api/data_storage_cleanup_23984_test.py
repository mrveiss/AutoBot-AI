# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A bulk cleanup of stored files is on the audit trail, and never removes what users attached to chats (#23984)."""

import asyncio
import os
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import data_storage, data_storage_cleanup_audit
from conversation_file_manager import ConversationFileManager
from testkit.async_bounds import bound_async_tests
from tests.helpers._audit_double import AuditDouble, unwritable_attempt

_REQUEST = SimpleNamespace(client=SimpleNamespace(host="198.51.100.7"))
_THREAD_WAIT_S = 5
_CONTENT = "the words of the report"
_DAY_S = 24 * 60 * 60


@pytest.fixture()
def data(tmp_path, monkeypatch):
    """The data folder, with one old and one new report."""
    monkeypatch.setattr(data_storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_storage_cleanup_audit, "request_actor", AsyncMock(return_value="admin-1"))
    for name in ("old.md", "new.md"):
        _plant(tmp_path / "reports" / name)
    past = time.time() - 40 * _DAY_S
    os.utime(tmp_path / "reports" / "old.md", (past, past))
    return tmp_path


@pytest.fixture(autouse=True)
def trail():
    """The durable audit writes of the route, in order."""
    audit = AuditDouble()
    with audit.patch():
        yield audit


def _plant(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_CONTENT, encoding="utf-8")


def _left(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.rglob("*") if path.is_file())


async def _clean(category: str = "reports", **fields):
    body = data_storage.StorageCleanupRequest(category=category, **{"dry_run": False, **fields})
    return await data_storage.cleanup_category(body, _REQUEST, None)


async def test_a_cleanup_leaves_two_rows_naming_who_what_and_how_much(data, trail):
    result = await _clean(older_than_days=30)
    assert result.files_removed == 1 and _left(data / "reports") == ["new.md"]
    attempted, done = trail.events
    assert trail.results == ["attempted", "success"] and done.metadata["attempt_id"] == attempted.id
    for event in trail.events:
        assert (event.action, event.actor_id, event.resource_id) == ("data_storage.cleanup", "admin-1", "reports")
        assert event.ip_address == "198.51.100.7" and event.metadata["details"]["older_than_days"] == 30
        assert _CONTENT not in str(event.to_dict())
    assert "files_removed" not in trail.details[0]
    assert {key: trail.details[1][key] for key in ("files_removed", "bytes_freed", "errors")} == {
        "files_removed": 1,
        "bytes_freed": len(_CONTENT),
        "errors": 0,
    }


async def test_a_cleanup_that_cannot_be_recorded_is_refused_and_removes_nothing(data, trail):
    trail.written = unwritable_attempt
    _plant(data / "reports.old" / "a.md")
    for cleanup in (_clean(), data_storage.cleanup_old_backups(_REQUEST, False, None)):
        with pytest.raises(HTTPException) as refused:
            await cleanup
        assert refused.value.status_code == 503
    assert trail.results == ["attempted", "attempted"]
    assert _left(data) == ["a.md", "new.md", "old.md"]


async def test_a_dry_run_writes_no_record_and_removes_nothing(data, trail):
    _plant(data / "reports.old" / "a.md")
    result = await _clean(dry_run=True)
    backups = await data_storage.cleanup_old_backups(_REQUEST, True, None)
    assert (result.files_removed, backups["total_count"]) == (2, 1)
    assert trail.events == [] and _left(data) == ["a.md", "new.md", "old.md"]


@pytest.mark.parametrize(
    "category", ["conversation_files", "conversation_files/sessions", "reports/../conversation_files"]
)
@pytest.mark.parametrize("dry_run", [False, True])
async def test_files_attached_to_chats_are_not_removed_in_bulk(data, trail, category, dry_run):
    """Their bytes wait for an approval (#20234); here they would leave database records that point at nothing."""
    attached = data / "conversation_files" / "sessions" / "c1" / "photo.png"
    _plant(attached)
    with pytest.raises(HTTPException) as refused:
        await _clean(category, dry_run=dry_run)  # a dry run gives no count of them either
    assert refused.value.status_code in (400, 403) and attached.exists() and trail.events == []
    if refused.value.status_code == 403:
        assert "only after an approval in the review queue" in refused.value.detail
    listed = {entry.path: entry for entry in data_storage.get_storage_categories()}
    assert listed["conversation_files"].can_cleanup is False and listed["reports"].can_cleanup is True


async def test_a_folder_that_is_not_offered_is_not_cleaned(data, trail):
    _plant(data / "uploads" / "a.bin")
    _plant(data / "reports" / "weekly" / "a.md")
    with pytest.raises(HTTPException) as refused:
        await _clean("uploads")
    assert refused.value.status_code == 403 and _left(data / "uploads") == ["a.bin"] and trail.events == []
    assert (await _clean("reports/weekly")).files_removed == 1  # control: a folder of an offered one is


async def test_nor_are_attachments_that_are_configured_to_be_elsewhere(data, trail, monkeypatch):
    kept = data / "reports" / "attached"
    _plant(kept / "photo.png")
    monkeypatch.setattr(ConversationFileManager, "default_paths", staticmethod(lambda: (kept, data / "files.db")))
    with pytest.raises(HTTPException) as refused:
        await _clean()
    assert refused.value.status_code == 403 and (kept / "photo.png").exists() and trail.events == []


async def test_nor_is_the_database_of_the_attachments(data, trail, monkeypatch):
    paths = (data / "conversation_files", data / "reports" / "files.db")
    _plant(paths[1])
    monkeypatch.setattr(ConversationFileManager, "default_paths", staticmethod(lambda: paths))
    with pytest.raises(HTTPException) as refused:
        await _clean()
    assert refused.value.status_code == 403 and paths[1].exists() and trail.events == []


async def test_a_result_that_cannot_be_recorded_is_named_in_the_answer(data, trail):
    trail.written = lambda event: event.outcome == "attempted"
    _plant(data / "reports.old" / "a.md")
    result = await _clean()
    backups = await data_storage.cleanup_old_backups(_REQUEST, False, None)
    assert result.files_removed == 2 and result.errors == [data_storage_cleanup_audit.OUTCOME_UNRECORDED]
    assert backups["message"].endswith(data_storage_cleanup_audit.OUTCOME_UNRECORDED)


async def test_a_file_that_stays_is_a_failed_row_without_its_name(data, trail, monkeypatch):
    unlink = Path.unlink

    def _refuse_old(path, *args, **kwargs):
        if path.name == "old.md":
            raise PermissionError(path)
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _refuse_old)
    result = await _clean()
    assert result.errors == ["Error removing old.md"] and _left(data / "reports") == ["old.md"]
    assert trail.results == ["attempted", "failed"] and trail.events[1].metadata["failure"] == "files_remain"
    assert (trail.details[1]["files_removed"], trail.details[1]["errors"]) == (1, 1)
    assert "old.md" not in str(trail.events[1].to_dict())


async def test_removed_backup_folders_are_on_record(data, trail):
    _plant(data / "reports.old" / "a.md")
    result = await data_storage.cleanup_old_backups(_REQUEST, False, None)
    assert result["total_count"] == 1 and not (data / "reports.old").exists()
    assert trail.results == ["attempted", "success"] and trail.events[0].resource_id == "old_backups"
    assert [details["directories"] for details in trail.details] == [["reports.old"]] * 2
    assert (trail.details[1]["files_removed"], trail.details[1]["bytes_freed"]) == (1, len(_CONTENT))
    assert trail.details[1]["directories_removed"] == ["reports.old"]


async def test_a_cleanup_that_raises_is_an_error_row_with_what_went_before(data, trail, monkeypatch):
    for name in ("one.old", "two.old"):
        _plant(data / name / "a.md")
        _plant(data / name / "b.md")
    rmtree, calls = shutil.rmtree, []

    def _second_fails(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 2:
            (path / "a.md").unlink()  # stops halfway through the second folder
            raise OSError("busy")
        rmtree(path, *args, **kwargs)

    monkeypatch.setattr(data_storage.shutil, "rmtree", _second_fails)
    with pytest.raises(HTTPException) as failed:
        await data_storage.cleanup_old_backups(_REQUEST, False, None)
    assert failed.value.status_code == 500 and trail.results == ["attempted", "error"]
    assert trail.events[1].metadata["failure"] == "OSError" and trail.details[1]["files_removed"] == 3
    assert trail.details[1]["bytes_freed"] == 3 * len(_CONTENT)
    assert trail.details[1]["directories_removed"] == [calls[0].name]


async def test_a_cancelled_cleanup_still_records_what_it_removed(data, trail, monkeypatch):
    started, release, unlink = threading.Event(), threading.Event(), Path.unlink

    def _slow(path, *args, **kwargs):
        started.set()
        release.wait(_THREAD_WAIT_S)
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _slow)
    cleanup = asyncio.create_task(_clean())
    assert await asyncio.to_thread(started.wait, _THREAD_WAIT_S)
    cleanup.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await cleanup
    assert trail.results == ["attempted", "success"] and trail.details[1]["files_removed"] == 2


bound_async_tests(globals())  # no pytest-timeout in the repo: bound each test here
