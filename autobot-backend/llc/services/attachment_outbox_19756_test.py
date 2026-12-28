# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attachment delete goes through the deletion outbox (#19756)."""

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from llc.models.attachment import LLCWorkItemAttachment
from llc.models.attachment_deletion import LLCAttachmentFileDeletion
from llc.services import attachment_files as files
from llc.services import attachment_outbox as outbox
from llc.services import removal_outbox
from llc.services.attachment_service import AttachmentNotFound, AttachmentService
from llc.services.attachment_test_support_19756 import (  # noqa: F401
    _COMPANY,
    _ITEM,
    _delete,
    _delete_session,
    _entry,
    _published,
    _read,
    _staged,
    _upload,
    _uploaded,
    _write,
    attachment_root,
)
from llc.storage_root import LLC_ATTACHMENT_VOLUME_MARKER
from testkit.fake_async_session import FakeAsyncSession, FakeResult


def _mounted(root: Path) -> Path:
    """Mark *root* as the mounted volume (#20226), as the first drain does for a root with content."""
    (root / LLC_ATTACHMENT_VOLUME_MARKER).write_text(outbox.storage_root_id(root) + "\n", encoding="utf-8")
    return root


@pytest.mark.asyncio
async def test_delete_records_the_removal_in_the_same_transaction_and_unlinks_after_commit(root):
    row = await _uploaded(root)
    path = Path(row.storage_path)
    on_disk_at_commit: list[bool] = []

    def at_commit(_n: int):
        on_disk_at_commit.append(path.exists())

    session = _delete_session(row, commit_error=at_commit)
    await _delete(session, row)

    assert on_disk_at_commit[0] is True  # the commit that deletes the row runs BEFORE the unlink
    entries = [o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)]
    assert len(entries) == 1 and entries[0].storage_path == str(path) and entries[0].attachment_id == row.id
    assert entries[0].root_id == outbox.storage_root_id(root)
    assert row in session.deleted and entries[0] in session.deleted  # cleared once the file was gone
    assert not path.exists()


@pytest.mark.asyncio
async def test_a_failed_delete_commit_leaves_the_file_and_unlinks_nothing(root):
    row = await _uploaded(root)
    with pytest.raises(RuntimeError):
        await _delete(_delete_session(row, commit_error=RuntimeError("commit failed")), row)
    assert Path(row.storage_path).exists()


@pytest.mark.asyncio
async def test_a_forced_unlink_failure_leaves_an_outbox_row_that_a_retry_clears(root):
    row = await _uploaded(root)
    path = Path(row.storage_path)
    session = _delete_session(row)
    with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
        await _delete(session, row)
    entry = next(o for o in session.added if isinstance(o, LLCAttachmentFileDeletion))
    assert entry not in session.deleted and path.exists()
    assert entry.attempts == 1 and "PermissionError" in entry.last_error

    retry = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0]), FakeResult([0])])
    result = await AttachmentService().drain_removals(retry)
    assert result["removed"] == 1 and not path.exists() and entry in retry.deleted and entry.attempts == 2


@pytest.mark.asyncio
async def test_a_failure_in_the_request_path_drain_does_not_fail_a_committed_delete(root, caplog):
    row = await _uploaded(root)
    session = _delete_session(row, commit_error=lambda n: RuntimeError("db gone") if n >= 2 else None)
    await _delete(session, row)  # must not raise: the row delete is already durable
    assert row in session.deleted and session.rollbacks == 1  # the entry stays for the sweep
    assert any("sweep will retry" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)


@pytest.mark.asyncio
async def test_a_lost_race_drains_nothing_and_unlinks_nothing(root):
    """Another worker holds the entry (SKIP LOCKED hides it): this drain claims nothing."""
    victim = root / "t" / "keep.txt"
    victim.parent.mkdir()
    _write(victim, b"keep")
    assert (
        await outbox.drain_removals(FakeAsyncSession(results=[FakeResult([])]), root, outbox.storage_root_id(root)) == 0
    )
    assert victim.exists()


def test_the_claim_is_skip_locked_oldest_attempt_first_and_excludes_stuck_and_foreign_entries(root):
    from sqlalchemy.dialects import postgresql

    claim = removal_outbox.claim_statement(outbox._policy("node-a"))
    sql = str(claim.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "FOR UPDATE SKIP LOCKED" in sql and "NULLS FIRST" in sql
    assert "root_id = 'node-a'" in sql and "stuck_at IS NULL" in sql and "last_attempt_at <=" in sql


@pytest.mark.asyncio
async def test_the_claim_runs_on_sqlite_and_selects_only_what_this_node_may_drain(tmp_path):
    from datetime import timedelta

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from autobot_shared.time_utils import now_utc

    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        f"sqlite+aiosqlite:///{tmp_path / 'o.db'}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(LLCAttachmentFileDeletion.__table__.create)
    now = now_utc()
    mine = [
        _entry(f"/x/{n}", tmp_path, root_id="me", **kw)
        for n, kw in enumerate(
            [{}, {"last_attempt_at": now - timedelta(days=1)}, {"last_attempt_at": now}, {"stuck_at": now}]
        )
    ]
    foreign = _entry("/x/f", tmp_path, root_id="other")
    made = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False
    )
    async with made() as session:
        session.add_all([*mine, foreign])
        await session.commit()
        claimed = (await session.execute(removal_outbox.claim_statement(outbox._policy("me")))).scalars().all()
    await engine.dispose()
    # never-attempted first, then the older attempt; not the just-tried one (backoff), the stuck one or the foreign one
    assert [e.storage_path for e in claimed] == ["/x/0", "/x/1"]


@pytest.mark.asyncio
async def test_removals_held_back_by_a_detached_volume_are_counted(root, tmp_path_factory):
    """#20226: they are never attempted, so they never become stuck; the result was all zeros."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from autobot_shared.time_utils import now_utc

    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        f"sqlite+aiosqlite:///{tmp_path_factory.mktemp('db') / 'o.db'}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(LLCAttachmentFileDeletion.__table__.create)
    waiting = [_entry(root / _COMPANY / f"{n}.txt", root, attempts=0) for n in range(2)]
    stuck = _entry(root / _COMPANY / "s.txt", root, stuck_at=now_utc())
    made = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False
    )
    async with made() as session:
        session.add_all([*waiting, stuck, _entry("/x/f", root, root_id="other")])
        await session.commit()
        detached = await AttachmentService().drain_removals(session)  # the root is empty: no marker, no content
        assert detached == {"removed": 0, "held_back": 2, "stuck": 1, "other_root": 1}
        assert all(e.attempts == 0 and e.stuck_at is None for e in waiting)
        assert await outbox.held_back_count(session, _mounted(root), outbox.storage_root_id(root)) == 0
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_stuck_entry_is_kept_marked_skipped_and_counted(root):
    from llc.storage_root import LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS

    _mounted(root)
    entry = _entry("/etc/passwd", root, attempts=LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS - 1)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([1]), FakeResult([0])])
    result = await AttachmentService().drain_removals(session)
    assert entry.stuck_at is not None and entry not in session.deleted and "ValueError" in entry.last_error
    assert result == {"removed": 0, "held_back": 0, "stuck": 1, "other_root": 0}


@pytest.mark.asyncio
async def test_a_failing_entry_does_not_stop_a_later_one_in_the_same_drain(root):
    bad = _entry("/etc/passwd", root)
    good_file = root / _COMPANY / "a.txt"
    good_file.parent.mkdir()
    _write(good_file, b"x")
    good = _entry(good_file, root)
    session = FakeAsyncSession(results=[FakeResult([bad, good]), FakeResult([0]), FakeResult([0])])
    result = await AttachmentService().drain_removals(session)
    assert result["removed"] == 1 and not good_file.exists() and bad not in session.deleted


@pytest.mark.asyncio
async def test_a_missing_parent_directory_is_a_failure_and_the_entry_stays(root):
    """An unmounted volume looks like 'nothing there'; clearing the entry would strand the real file."""
    _mounted(root)
    gone = root / _COMPANY / _ITEM / f"{uuid.uuid4()}.txt"  # tenant directory does not exist
    entry = _entry(gone, root)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0]), FakeResult([0])])
    assert (await AttachmentService().drain_removals(session))["removed"] == 0
    assert entry not in session.deleted and "FileNotFoundError" in entry.last_error and entry.attempts == 1


@pytest.mark.asyncio
async def test_a_missing_root_leaves_the_entry_untouched(tmp_path, caplog):
    """#20226: an absent root drains nothing; no attempt is recorded, so it never goes stuck."""
    absent = tmp_path / "unmounted"
    target = absent / _COMPANY / "a.txt"
    entry = _entry(target, absent)
    session = FakeAsyncSession(results=[FakeResult([entry])])
    assert await outbox.drain_removals(session, absent, entry.root_id) == 0
    assert entry not in session.deleted and entry.attempts in (None, 0) and not session.statements
    assert sum("not the mounted volume" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_a_detached_volume_keeps_every_owed_removal_and_clears_nothing(tmp_path):
    """#20226: the bare mountpoint (empty, or with a recreated directory) is not the volume."""
    mountpoint = tmp_path / "mnt"
    (mountpoint / _COMPANY / _ITEM).mkdir(parents=True)  # an upload recreated the tree on the host
    entries = [_entry(mountpoint / _COMPANY / _ITEM / f"{uuid.uuid4()}.txt", mountpoint) for _ in range(3)]
    session = FakeAsyncSession(results=[FakeResult(entries)])
    with patch("llc.services.attachment_outbox.LLC_ATTACHMENT_ROOT_ID_OVERRIDE", "the-volume"):
        _write(mountpoint / LLC_ATTACHMENT_VOLUME_MARKER, b"another-volume\n")
        assert await outbox.drain_removals(session, mountpoint, "the-volume") == 0
    assert not session.deleted and all(e.attempts in (None, 0) and e.stuck_at is None for e in entries)


@pytest.mark.asyncio
async def test_a_matching_marker_drains_and_a_file_gone_on_that_volume_still_clears(root):
    _mounted(root)
    parent = root / _COMPANY / _ITEM
    parent.mkdir(parents=True)
    entry = _entry(parent / f"{uuid.uuid4()}.txt", root)
    session = FakeAsyncSession(results=[FakeResult([entry])])
    assert await outbox.drain_removals(session, root, entry.root_id) == 1 and entry in session.deleted


def test_a_root_with_content_and_no_marker_is_adopted_but_an_empty_root_is_not(tmp_path):
    legacy, empty = tmp_path / "legacy", tmp_path / "empty"
    (legacy / "t").mkdir(parents=True)
    empty.mkdir()
    assert outbox.volume_present(legacy, "id-1")
    assert (legacy / LLC_ATTACHMENT_VOLUME_MARKER).read_text(encoding="utf-8").strip() == "id-1"
    assert not outbox.volume_present(empty, "id-1") and not (empty / LLC_ATTACHMENT_VOLUME_MARKER).exists()
    assert not outbox.volume_present(tmp_path / "absent", "id-1")


def test_a_root_holding_only_staging_is_not_adopted(tmp_path):
    root = tmp_path / "bare"
    (root / ".staging").mkdir(parents=True)
    (root / ".staging" / "upload.part").write_bytes(b"x")
    assert not outbox.volume_present(root, "id-1")
    assert not (root / LLC_ATTACHMENT_VOLUME_MARKER).exists()


@pytest.mark.asyncio
async def test_a_file_missing_under_a_present_parent_still_counts_as_removed(root):
    parent = root / _COMPANY / _ITEM
    parent.mkdir(parents=True)
    entry = _entry(parent / f"{uuid.uuid4()}.txt", root)
    session = FakeAsyncSession(results=[FakeResult([entry])])
    assert await outbox.drain_removals(session, root, entry.root_id) == 1 and entry in session.deleted


@pytest.mark.asyncio
async def test_the_sweep_warns_with_a_count_and_no_path_when_entries_belong_to_another_node(caplog):
    from unittest.mock import AsyncMock

    from llc.scheduler import attachment_file_sweep as sweep

    service = AsyncMock()
    service.drain_removals.return_value = {"removed": 0, "held_back": 4, "stuck": 0, "other_root": 3}
    service.sweep_staging.return_value = {}
    with (
        patch.object(sweep, "get_attachment_service", return_value=service),
        patch.object(sweep, "attachment_storage_root", return_value="root"),
        patch.object(sweep.orphans, "propose_orphan_files", new=AsyncMock(return_value=({}, None))),
        patch.object(sweep, "get_async_session_factory", return_value=FakeAsyncSession),
    ):
        await sweep._async_sweep()
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("3 attachment file removal(s) belong to another node" in m for m in warned)
    assert any("4 attachment file removal(s) wait for the attachment volume" in m for m in warned)


@pytest.mark.asyncio
async def test_the_outbox_logs_survive_a_failing_orphan_pass(caplog):
    from unittest.mock import AsyncMock

    from llc.scheduler import attachment_file_sweep as sweep

    service = AsyncMock()
    service.drain_removals.return_value = {"removed": 0, "held_back": 0, "stuck": 2, "other_root": 3}
    service.sweep_staging.return_value = {}
    with (
        patch.object(sweep, "get_attachment_service", return_value=service),
        patch.object(sweep, "attachment_storage_root", return_value="root"),
        patch.object(sweep.orphans, "propose_orphan_files", new=AsyncMock(side_effect=RuntimeError("db down"))),
        patch.object(sweep, "get_async_session_factory", return_value=FakeAsyncSession),
        pytest.raises(RuntimeError),
    ):
        await sweep._async_sweep()
    text = [r.getMessage() for r in caplog.records]
    assert any("3 attachment file removal(s) belong to another node" in m for m in text)
    assert any("2 attachment file removal(s) are stuck" in m for m in text)


def test_the_root_identity_follows_the_root_and_the_override(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert outbox.storage_root_id(a) == outbox.storage_root_id(a) != outbox.storage_root_id(b)
    with patch("llc.services.attachment_outbox.LLC_ATTACHMENT_ROOT_ID_OVERRIDE", "shared-volume"):
        assert outbox.storage_root_id(a) == outbox.storage_root_id(b) == "shared-volume"


@pytest.mark.asyncio
async def test_an_outbox_path_outside_the_root_is_refused_and_recorded(root, tmp_path_factory):
    _mounted(root)
    outside = tmp_path_factory.mktemp("elsewhere") / "keep.txt"
    _write(outside, b"keep")
    entry = _entry(outside, root)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0]), FakeResult([0])])
    assert (await AttachmentService().drain_removals(session))["removed"] == 0
    assert _read(outside) == b"keep" and entry not in session.deleted and "ValueError" in entry.last_error


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["root", "staging"])
async def test_an_outbox_path_naming_the_root_or_staging_is_refused(root, target):
    _mounted(root)
    victim = root / files.STAGING_DIRNAME / f"{uuid.uuid4()}.part" if target == "staging" else root
    victim.parent.mkdir(parents=True, exist_ok=True)
    if target == "staging":
        _write(victim, b"staged")
    entry = _entry(victim, root)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0]), FakeResult([0])])
    assert (await AttachmentService().drain_removals(session))["removed"] == 0
    assert victim.exists() and entry.last_error


@pytest.mark.asyncio
async def test_foreign_stuck_entries_are_counted_as_another_nodes(root):
    session = FakeAsyncSession(results=[FakeResult([0]), FakeResult([2])])
    assert await outbox.outbox_counts(session, "me") == {"stuck": 0, "other_root": 2}
    from sqlalchemy.dialects import postgresql

    other_sql = str(session.statements[1].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "root_id != 'me'" in other_sql and "stuck_at" not in other_sql


@pytest.mark.asyncio
async def test_a_publish_failure_then_a_delete_removes_the_staged_bytes(root):
    with patch("llc.services.attachment_files.os.replace", side_effect=OSError("disk full")):
        row = await _upload(FakeAsyncSession())
    staged = files.staging_path(root, str(row.id))
    assert staged.exists()

    session = _delete_session(row)
    await _delete(session, row)

    entries = [o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)]
    assert {e.storage_path for e in entries} == {row.storage_path, str(staged)}
    assert not staged.exists() and all(e in session.deleted for e in entries)
    assert not (root / files.STAGING_DIRNAME / files.QUARANTINE_DIRNAME).exists()


@pytest.mark.asyncio
async def test_a_delete_with_nothing_staged_enqueues_only_the_published_file(root):
    row = await _uploaded(root)
    session = _delete_session(row)
    await _delete(session, row)
    assert len([o for o in session.added if isinstance(o, LLCAttachmentFileDeletion)]) == 1


@pytest.mark.asyncio
async def test_a_delete_that_won_the_publish_race_removes_the_staged_file_through_the_same_route(root):
    _mounted(root)
    session = FakeAsyncSession(default_result=FakeResult([]))  # upload()'s row lock finds nothing: deleted first
    with pytest.raises(AttachmentNotFound):
        await AttachmentService().upload(
            session, company_id=_COMPANY, work_item_id=_ITEM, filename="a.txt", content_type="text/plain", content=b"x"
        )
    (staged,) = _staged(root)
    row = LLCWorkItemAttachment(
        id=uuid.UUID(staged.stem),
        company_id=uuid.UUID(_COMPANY),
        work_item_id=uuid.UUID(_ITEM),
        filename="a.txt",
        storage_path=str(root / _COMPANY / _ITEM / f"{staged.stem}.txt"),
    )
    await _delete(_delete_session(row), row)
    assert _staged(root) == [] and _published(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["other-id", "quarantine", "staging-other-name"])
async def test_a_forged_entry_cannot_reach_anything_else_under_staging(root, kind):
    _mounted(root)
    mine = uuid.uuid4()
    staging = root / files.STAGING_DIRNAME
    victims = {
        "other-id": staging / f"{uuid.uuid4()}.part",
        "quarantine": staging / files.QUARANTINE_DIRNAME / f"{mine}.123.part",
        "staging-other-name": staging / "notes.txt",
    }
    victim = victims[kind]
    victim.parent.mkdir(parents=True, exist_ok=True)
    _write(victim, b"keep")
    entry = _entry(victim, root, attachment_id=mine)
    session = FakeAsyncSession(results=[FakeResult([entry])])
    assert await outbox.drain_removals(session, root, entry.root_id) == 0
    assert victim.exists() and entry not in session.deleted and "ValueError" in entry.last_error


@pytest.mark.asyncio
async def test_the_entrys_own_staged_file_is_removable_but_not_through_another_attachments_entry(root):
    _mounted(root)
    mine, other = uuid.uuid4(), uuid.uuid4()
    staged = files.stage_bytes(root, str(mine), b"x")
    refused = _entry(staged, root, attachment_id=other)
    allowed = _entry(staged, root, attachment_id=mine)
    session = FakeAsyncSession(results=[FakeResult([refused])])
    assert await outbox.drain_removals(session, root, refused.root_id) == 0 and staged.exists()
    session = FakeAsyncSession(results=[FakeResult([allowed])])
    assert await outbox.drain_removals(session, root, allowed.root_id) == 1 and not staged.exists()


@pytest.mark.asyncio
async def test_an_outbox_entry_into_another_companys_tree_is_refused_and_recorded(root):
    """#17416: in the shared root but not in the entry's own company tree -- must not unlink."""
    other = root / str(uuid.uuid4()) / _ITEM / f"{uuid.uuid4()}.txt"
    other.parent.mkdir(parents=True)
    _write(other, b"theirs")
    entry = _entry(other, root, company_id=uuid.UUID(_COMPANY))
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0]), FakeResult([0])])
    assert (await AttachmentService().drain_removals(session))["removed"] == 0
    assert _read(other) == b"theirs" and entry not in session.deleted and "ValueError" in entry.last_error
