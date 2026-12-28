# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Orphan attachment files are counted and proposed, never touched (#20160, #17038)."""

import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from llc.models.enums import ApprovalStatus
from llc.services import attachment_orphans as orphans
from llc.services.attachment_test_support_19756 import _COMPANY, _ITEM, _write, attachment_root  # noqa: F401
from testkit.fake_async_session import FakeAsyncSession, FakeResult


def _final_file(root: Path, name: str, age: int = 7200) -> Path:
    directory = root / _COMPANY / _ITEM
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    _write(path, b"data")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def _session(known=(), pending=(), rejected=()) -> FakeAsyncSession:
    """Answers in query order: pending proposals, row paths, outbox paths, rejected proposals."""
    return FakeAsyncSession(
        results=[FakeResult(list(pending)), FakeResult(list(known)), FakeResult([]), FakeResult(list(rejected))]
    )


def _proposal(status: ApprovalStatus, digest: str = "x") -> SimpleNamespace:
    return SimpleNamespace(status=status.value, decided_at=None, context={"digest": digest})


@pytest.fixture(name="request_approval")
def _request_approval():
    with patch.object(orphans.ApprovalService, "request_approval", new=AsyncMock(return_value="approval")) as mock:
        yield mock


@pytest.mark.asyncio
async def test_a_file_with_no_row_is_counted_and_proposed_and_left_in_place(root, request_approval):
    kept = _final_file(root, f"{uuid.uuid4()}.txt")
    orphan = _final_file(root, f"{uuid.uuid4()}.txt")
    counts, approval = await orphans.propose_orphan_files(_session(known=[str(kept)]), root)

    assert counts == {"orphan_files": 1, "orphan_proposed": 1, "orphan_pending": 0} and approval == "approval"
    payload = request_approval.await_args.kwargs["payload"]
    assert payload["count"] == 1 and payload["files"] == [str(orphan.relative_to(root))]
    assert payload["kind"] == orphans.PROPOSAL_KIND and request_approval.await_args.kwargs["company_id"] is None
    assert kept.exists() and orphan.exists()  # nothing deleted, moved or rewritten


@pytest.mark.asyncio
async def test_staging_the_volume_marker_and_young_files_are_not_orphans(root, request_approval):
    (root / ".staging").mkdir()
    _write(root / ".staging" / f"{uuid.uuid4()}.part", b"s")
    _write(root / ".autobot-storage-id", b"id")
    _final_file(root, f"{uuid.uuid4()}.txt", age=0)  # may be a publish whose row is in flight

    counts, approval = await orphans.propose_orphan_files(_session(), root)

    assert counts["orphan_files"] == 0 and approval is None
    request_approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_file_with_an_owed_removal_is_not_an_orphan(root, request_approval):
    owed = _final_file(root, f"{uuid.uuid4()}.txt")
    session = FakeAsyncSession(results=[FakeResult([]), FakeResult([]), FakeResult([str(owed)]), FakeResult([])])
    counts, _ = await orphans.propose_orphan_files(session, root)
    assert counts["orphan_files"] == 0
    request_approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_pending_proposal_stops_a_second_one_and_skips_the_scan(root, request_approval):
    _final_file(root, f"{uuid.uuid4()}.txt")
    session = _session(pending=[_proposal(ApprovalStatus.PENDING)])
    counts, approval = await orphans.propose_orphan_files(session, root)
    assert counts == {"orphan_files": 0, "orphan_proposed": 0, "orphan_pending": 1} and approval is None
    assert len(session.statements) == 1
    request_approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_recent_rejection_of_the_same_set_suppresses_the_proposal(root, request_approval):
    orphan = _final_file(root, f"{uuid.uuid4()}.txt")
    digest = orphans._digest([str(orphan.relative_to(root))])
    session = _session(rejected=[_proposal(ApprovalStatus.REJECTED, digest)])
    counts, approval = await orphans.propose_orphan_files(session, root)
    assert counts["orphan_files"] == 1 and counts["orphan_proposed"] == 0 and approval is None
    request_approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_listed_files_are_capped_but_the_count_is_not(root, request_approval):
    for _ in range(3):
        _final_file(root, f"{uuid.uuid4()}.txt")
    with patch.object(orphans, "LLC_ATTACHMENT_ORPHAN_LISTED_MAX", 2):
        counts, _ = await orphans.propose_orphan_files(_session(), root)
    payload = request_approval.await_args.kwargs["payload"]
    assert counts["orphan_files"] == payload["count"] == 3
    assert len(payload["files"]) == 2 and payload["files_truncated"] is True


def test_the_scan_stops_at_its_file_limit_and_never_follows_a_symlink(tmp_path):
    for index in range(3):
        _final_file(tmp_path, f"{index}.txt")
    (tmp_path / _COMPANY / _ITEM / "link.txt").symlink_to(tmp_path / _COMPANY / _ITEM / "0.txt")
    files, truncated = orphans.scan_final_store(tmp_path, 60, 2)
    assert len(files) == 2 and truncated is True
    every, _ = orphans.scan_final_store(tmp_path, 60, 10)
    assert all(not p.is_symlink() for p in every) and len(every) == 3


def test_a_file_that_vanishes_or_cannot_be_read_mid_walk_is_skipped_not_fatal(tmp_path):
    for name in ("gone.txt", "denied.txt", "kept.txt"):
        _final_file(tmp_path, name)
    real_stat = Path.stat

    def _stat(self, *args, **kwargs):
        if self.name == "gone.txt":
            raise FileNotFoundError(self.name)
        if self.name == "denied.txt":
            raise PermissionError(self.name)
        return real_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", _stat), patch.object(orphans.logger, "warning") as warned:
        files, truncated = orphans.scan_final_store(tmp_path, 60, 10)
    assert [p.name for p in files] == ["kept.txt"] and truncated is False
    warned.assert_called_once()  # an unreadable file is logged with its path, never silent
    assert warned.call_args.args[1].name == "denied.txt"


def _note(events: list[str], name: str):
    return lambda *_args: events.append(name)


@pytest.mark.asyncio
async def test_the_sweep_commits_before_it_publishes_the_proposal():
    from llc.scheduler import attachment_file_sweep as sweep

    service = AsyncMock()
    service.drain_removals.return_value = {"removed": 0, "held_back": 0, "stuck": 0, "other_root": 0}
    service.sweep_staging.return_value = {}
    approval = SimpleNamespace(id=uuid.uuid4())
    session = FakeAsyncSession()
    events: list[str] = []
    with (
        patch.object(sweep, "get_attachment_service", return_value=service),
        patch.object(sweep, "attachment_storage_root", return_value="root"),
        patch.object(
            sweep.orphans,
            "propose_orphan_files",
            new=AsyncMock(return_value=({"orphan_files": 2, "orphan_proposed": 1}, approval)),
        ),
        patch.object(sweep, "get_async_session_factory", return_value=lambda: session),
        patch.object(sweep.ApprovalService, "publish_requested", new=AsyncMock(side_effect=_note(events, "publish"))),
    ):
        session.commit = AsyncMock(side_effect=_note(events, "commit"))
        result = await sweep._async_sweep()
    assert events == ["commit", "publish"] and result["orphan_files"] == 2
