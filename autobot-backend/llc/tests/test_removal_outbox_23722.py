# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both removal outboxes drain through one owner and keep their differences (#23722)."""

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.dialects import postgresql

from llc.models.code_source_removal import LLCCodeSourceRemoval
from llc.services import attachment_outbox as files_outbox
from llc.services import code_source_removal as sources
from llc.services import removal_outbox
from llc.services.attachment_service import AttachmentService
from llc.services.attachment_test_support_19756 import _COMPANY, _entry, attachment_root  # noqa: F401
from llc.storage_root import LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS, LLC_ATTACHMENT_VOLUME_MARKER
from testkit.fake_async_session import FakeAsyncSession, FakeResult


def _mark(root: Path, root_id: str) -> None:
    (root / LLC_ATTACHMENT_VOLUME_MARKER).write_text(root_id + "\n", encoding="utf-8")


def _file_entry(root: Path, **kw):
    return _entry(root / _COMPANY / "a.txt", root, **kw)


def _source_entry(attempts: int = 0) -> LLCCodeSourceRemoval:
    return LLCCodeSourceRemoval(
        id=uuid.uuid4(), project_id=uuid.uuid4(), company_id=uuid.uuid4(), code_source_id="src-1", attempts=attempts
    )


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
async def test_both_outboxes_drain_through_the_shared_owner(root):
    _mark(root, "node-a")
    shared = AsyncMock(return_value=removal_outbox.Drained(0, 0))
    with patch.object(removal_outbox, "drain_outbox", shared):
        await files_outbox.drain_removals(FakeAsyncSession(), root, "node-a")
        await sources.drain_source_removals(FakeAsyncSession(results=[FakeResult([0])]))
    assert [call.args[1].entry for call in shared.await_args_list] == [files_outbox.Entry, sources.Entry]


@pytest.mark.asyncio
async def test_only_the_owning_node_with_a_verified_volume_drains_attachments(root):
    _mark(root, "another-volume")
    session = FakeAsyncSession(results=[FakeResult([_file_entry(root)])])
    assert await files_outbox.drain_removals(session, root, "node-a") == 0
    assert not session.statements and not session.deleted and session.commits == 0
    assert "root_id = " in _sql(removal_outbox.claim_statement(files_outbox._policy("node-a")))


@pytest.mark.asyncio
async def test_any_worker_drains_code_sources():
    entry = _source_entry()
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0])])
    with patch.object(sources, "_remove_source", AsyncMock(return_value=None)):
        assert await sources.drain_source_removals(session) == {"removed": 1, "failed": 0, "stuck": 0}
    assert session.deleted == [entry] and session.commits == 1
    assert sources._policy().conditions == ()


@pytest.mark.parametrize("ids", [[uuid.uuid4()], []])
def test_an_explicit_id_list_skips_the_retry_gap_for_attachments_only(ids):
    files_sql = _sql(removal_outbox.claim_statement(files_outbox._policy("node-a"), ids))
    sources_sql = _sql(removal_outbox.claim_statement(sources._policy(), ids))
    assert "last_attempt_at <=" not in files_sql and "last_attempt_at <=" in sources_sql
    # An empty list filters too: it must never widen to every entry.
    assert f"{files_outbox.Entry.__tablename__}.id IN" in files_sql
    assert f"{sources.Entry.__tablename__}.id IN" in sources_sql


@pytest.mark.parametrize("feature, args", [(files_outbox, ("node-a",)), (sources, ())])
def test_the_claim_is_locked_ordered_and_limited_by_the_constant_read_at_call_time(feature, args):
    with patch.object(feature, "MAX_REMOVALS_PER_DRAIN", 7):
        statement = removal_outbox.claim_statement(feature._policy(*args))
    sql, table = " ".join(_sql(statement).split()), feature.Entry.__tablename__
    assert "stuck_at IS NULL" in sql and "last_attempt_at <=" in sql and "FOR UPDATE SKIP LOCKED" in sql
    assert f"ORDER BY {table}.last_attempt_at ASC NULLS FIRST, {table}.created_at LIMIT" in sql
    assert 7 in statement.compile(dialect=postgresql.dialect()).params.values()


@pytest.mark.asyncio
async def test_a_stuck_attachment_entry_is_kept_and_counted_with_no_approval(root):
    _mark(root, files_outbox.storage_root_id(root))
    entry = _file_entry(root, attempts=LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS - 1)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([1]), FakeResult([0])])
    with patch.object(files_outbox, "_unlink", side_effect=OSError("busy")):
        result = await AttachmentService().drain_removals(session)
    assert result == {"removed": 0, "held_back": 0, "stuck": 1, "other_root": 0}
    assert entry.stuck_at is not None and not session.deleted and not session.added


@pytest.mark.asyncio
async def test_a_stuck_code_source_entry_is_kept_and_proposed_for_approval():
    entry = _source_entry(attempts=sources.LLC_CODE_SOURCE_REMOVAL_MAX_ATTEMPTS - 1)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([1])])
    with patch.object(sources, "_remove_source", AsyncMock(return_value="still there")):
        assert (await sources.drain_source_removals(session))["stuck"] == 1
    assert entry.stuck_at is not None and not session.deleted
    proposing = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([]), FakeResult([])])
    with patch.object(sources, "ApprovalService") as approval:
        approval.return_value.request_approval = AsyncMock(return_value="a1")
        assert await sources.propose_stuck(proposing) == ["a1"]
    assert approval.return_value.request_approval.await_args.kwargs["company_id"] == entry.company_id


@pytest.mark.asyncio
async def test_an_attachment_failure_keeps_type_and_message(root):
    _mark(root, "node-a")
    entry = _file_entry(root)
    with patch.object(files_outbox, "_unlink", side_effect=OSError("disk busy")):
        await files_outbox.drain_removals(FakeAsyncSession(results=[FakeResult([entry])]), root, "node-a")
    assert entry.last_error == "OSError: disk busy"


@pytest.mark.asyncio
async def test_an_unexpected_attachment_error_propagates_and_commits_nothing(root):
    _mark(root, "node-a")
    session = FakeAsyncSession(results=[FakeResult([_file_entry(root)])])
    with patch.object(files_outbox, "_unlink", side_effect=RuntimeError("bug")), pytest.raises(RuntimeError):
        await files_outbox.drain_removals(session, root, "node-a")
    assert session.commits == 0 and not session.deleted


@pytest.mark.asyncio
async def test_a_raising_code_source_removal_stores_and_logs_the_type_only_with_the_traceback(caplog):
    entry = _source_entry()
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0])])
    with patch.object(sources, "_remove_source", AsyncMock(side_effect=KeyError("/private/clone"))):
        assert (await sources.drain_source_removals(session))["failed"] == 1
    assert entry.last_error == "KeyError"
    failed = [r for r in caplog.records if "failed (attempt" in r.getMessage()]
    assert [r.getMessage() for r in failed] == [f"#22642: code source removal {entry.id} failed (attempt 1): KeyError"]
    assert any(r.exc_info for r in caplog.records if "raised" in r.getMessage())


@pytest.mark.asyncio
async def test_a_returned_code_source_reason_is_a_failure_truncated_to_500_characters():
    entry = _source_entry()
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([0])])
    with patch.object(sources, "_remove_source", AsyncMock(return_value="x" * 600)):
        assert (await sources.drain_source_removals(session))["failed"] == 1
    assert entry.last_error == "x" * 500 and not session.deleted


def _own_limits(feature, prefix: str, max_attempts: int, retry_seconds: int):
    """Give *feature* limits of its own: the shipped defaults of the two outboxes are equal."""
    return patch.multiple(feature, **{f"{prefix}_MAX_ATTEMPTS": max_attempts, f"{prefix}_RETRY_SECONDS": retry_seconds})


def test_each_outbox_reads_its_own_limits():
    with (
        _own_limits(files_outbox, "LLC_ATTACHMENT_REMOVAL", 3, 31),
        _own_limits(sources, "LLC_CODE_SOURCE_REMOVAL", 5, 57),
    ):
        files_policy, sources_policy = files_outbox._policy("node-a"), sources._policy()
    assert (files_policy.max_attempts, files_policy.retry_seconds, files_policy.batch_limit) == (3, 31, 100)
    assert (sources_policy.max_attempts, sources_policy.retry_seconds, sources_policy.batch_limit) == (5, 57, 50)


def _failure_lines(caplog) -> list[str]:
    messages = [record.getMessage() for record in caplog.records]
    return [message for message in messages if "failed (attempt" in message or "is stuck after" in message]


@pytest.mark.asyncio
async def test_an_attachment_entry_gets_stuck_at_its_own_limit_and_says_so(root, caplog):
    _mark(root, "node-a")
    entry = _file_entry(root, attempts=2)
    session = FakeAsyncSession(results=[FakeResult([entry])])
    with (
        _own_limits(files_outbox, "LLC_ATTACHMENT_REMOVAL", 3, 31),
        patch.object(files_outbox, "_unlink", side_effect=OSError("busy")),
    ):
        await files_outbox.drain_removals(session, root, "node-a")
    assert _failure_lines(caplog) == [
        f"#19756: attachment file removal {entry.id} failed (attempt 3): busy",
        f"#19756: attachment file removal {entry.id} is stuck after 3 attempts; kept for a person",
    ]


@pytest.mark.asyncio
async def test_a_code_source_entry_gets_stuck_at_its_own_limit_and_says_so(caplog):
    entry = _source_entry(attempts=4)
    session = FakeAsyncSession(results=[FakeResult([entry]), FakeResult([1])])
    with (
        _own_limits(sources, "LLC_CODE_SOURCE_REMOVAL", 5, 57),
        patch.object(sources, "_remove_source", AsyncMock(return_value="still there")),
    ):
        await sources.drain_source_removals(session)
    assert _failure_lines(caplog) == [
        f"#22642: code source removal {entry.id} failed (attempt 5): still there",
        f"#22642: code source removal {entry.id} is stuck after 5 attempts; proposed for review",
    ]
