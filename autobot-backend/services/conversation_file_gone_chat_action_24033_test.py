# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attachments whose chat is gone are counted, and removed only after a person said yes (#24033, #17038).

Real SQLite with the real schema, the real storage folder, proposer, gate and executor. The approval session is a
fake that keeps what was added, and the chats are files in a folder.
"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import conversation_file_gone_chat as gone_chat
from chat_history import gone_chats
from conversation_file_manager import ConversationFileManager
from models.approval import Approval, ApprovalComment
from services import conversation_file_cleanup_scheduler as scheduler
from services import conversation_file_gone_chat_action as action
from services.approval_execution import action_needs_elevated_approver, is_server_only_action
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import BLOCKING_STATUSES
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession, apply_update_claim
from testkit.fake_result import FakeResult

pytestmark = pytest.mark.asyncio

_CLEANUP = "conversation_file.gone_chat_cleanup"


def _session() -> ApprovalClaimSession:
    """Answers the approval gate, and the question which requests of one requester stand already."""

    def _answer(statement):
        columns = [c.key for c in statement.selected_columns] if getattr(statement, "is_select", False) else []
        if columns != ["context"]:
            return apply_update_claim(session, statement)
        asked_for = statement.compile().params["requested_by_agent_1"]
        return FakeResult(
            [
                a.context
                for a in _requests(session)
                if a.requested_by_agent == asked_for and a.status in BLOCKING_STATUSES
            ]
        )

    session = ApprovalClaimSession(default_result=_answer)
    return session


def _requests(session) -> list[Approval]:
    return [o for o in session.added if isinstance(o, Approval)]


class _Chats:
    """The chats as files in a folder; an id with a slash cannot be looked up, as in the real manager."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def chats_directory(self) -> str:
        return str(self.folder)

    async def session_exists(self, session_id: str) -> bool:
        if "/" in session_id:
            raise ValueError("not a chat id")
        return (self.folder / f"{session_id}_chat.json").exists()

    def write(self, session_id: str) -> None:
        (self.folder / f"{session_id}_chat.json").write_text("{}", encoding="utf-8")


def _transcript_folder(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "transcripts"
    folder.mkdir()
    for module in ("conversation_file_gone_chat", "chat_history.gone_chats", "chat_history.legacy_transcripts"):
        monkeypatch.setattr(f"{module}.legacy_conversation_transcripts_dir", lambda: folder)
    return folder


def _audit_fakes(seen):
    """Stand-ins for the two audit writes; they keep what was written."""

    async def attempt(operation, **fields):
        seen.audit.append((operation, "attempted", fields))
        return SimpleNamespace(operation=operation) if seen.audit_ok else None

    async def outcome(event, result, failure=None, details=None):
        seen.audit.append((event.operation, result, details))
        return seen.outcome_ok

    return attempt, outcome


@pytest.fixture
async def world(tmp_path, monkeypatch, approval_chain):  # noqa: F811
    manager = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    manager._initialize_schema()
    manager._invalidate_session_cache = AsyncMock()
    (tmp_path / "chats").mkdir()
    seen = SimpleNamespace(
        manager=manager, session=_session(), chain=approval_chain, audit=[], audit_ok=True, outcome_ok=True
    )
    seen.chats = _Chats(tmp_path / "chats")
    seen.chats.write("s-kept")
    seen.transcripts = _transcript_folder(tmp_path, monkeypatch)

    @asynccontextmanager
    async def opened():
        yield seen.session

    attempt, outcome = _audit_fakes(seen)

    approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
    monkeypatch.setenv("AUTOBOT_CONVERSATION_FILE_GONE_CHAT_MIN_AGE_SECONDS", "3600")
    monkeypatch.setattr("services.approval_execution._DECLINED_HANDLERS", {})
    monkeypatch.setattr(action, "ChatHistoryManager", lambda: seen.chats)
    monkeypatch.setattr(action, "record_control_attempt", attempt)
    monkeypatch.setattr(action, "record_control_outcome", outcome)
    monkeypatch.setattr("conversation_file_manager.get_conversation_file_manager", AsyncMock(return_value=manager))
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: opened)
    action.register_gone_chat_cleanup()
    return seen


async def _sql(manager, sql, args=()):
    connection = await manager._get_async_db_connection()
    try:
        async with connection.execute(sql, args) as cursor:
            rows = await cursor.fetchall()
        await connection.commit()
        return [tuple(row) for row in rows]
    finally:
        await connection.close()


async def _age(world) -> None:
    """Every file and link so far is a day old; an earlier file stays the older one, so their order is known."""
    older = "UPDATE conversation_files SET uploaded_at = datetime('now', '-1 day', '-' || (60 - rowid) || ' seconds')"
    await _sql(world.manager, older)
    await _sql(world.manager, "UPDATE session_file_associations SET associated_at = datetime('now', '-1 day')")


async def _stored(world, session_id: str, name: str) -> dict:
    return await world.manager.add_file(session_id, name.encode(), name, uploaded_by="u")


async def _left_behind(world) -> dict:
    """Two files of deleted chats and one of a chat that exists; name -> what the store returned."""
    files = {
        name: await _stored(world, session_id, name)
        for session_id, name in (("s-gone", "a.txt"), ("s-gone-2", "bb.txt"), ("s-kept", "kept.txt"))
    }
    await _age(world)
    return files


async def _live(world) -> set[str]:
    rows = await _sql(world.manager, "SELECT original_filename FROM conversation_files WHERE is_deleted = 0")
    return {name for (name,) in rows}


def _bytes_of(world) -> set[bytes]:
    return {path.read_bytes() for path in world.manager.storage_dir.rglob("*") if path.is_file()}


async def _decide(world, decision: str) -> None:
    decide = getattr(ApprovalGateService(world.session), decision)
    await decide(world.session.approval.id, decided_by="root", author_type="human", comment=None)


async def test_the_request_names_the_files_and_removes_nothing(world):
    files = await _left_behind(world)

    assert await action.propose_gone_chat_files(world.manager)

    request = world.session.approval
    assert (request.status, request.approval_type) == ("pending", "destructive_action")
    assert request.context == {
        "action": action.ACTION,
        "files": {
            files["a.txt"]["file_id"]: "a.txt (5 B, chat s-gone)",
            files["bb.txt"]["file_id"]: "bb.txt (6 B, chat s-gone-2)",
        },
        "hashes": {files[name]["file_id"]: files[name]["file_hash"] for name in ("a.txt", "bb.txt")},
        "transcripts": "present",
    }
    assert request.title == "Remove 2 files without a chat (11 B)"
    assert "- a.txt (5 B, chat s-gone)" in request.description
    assert "Files are stored for 3 chats, and 1 of those chats were found." in request.description
    assert await _live(world) == {"a.txt", "bb.txt", "kept.txt"}
    assert _bytes_of(world) == {b"a.txt", b"bb.txt", b"kept.txt"}
    assert world.chain.operations == ["conversation_file.gone_chat_proposed"]


async def test_a_file_that_another_chat_uses_or_that_is_new_is_left_alone(world):
    shared = await _stored(world, "s-gone", "shared.txt")
    link = "INSERT INTO session_file_associations (session_id, file_id) VALUES ('s-kept', ?)"
    await _sql(world.manager, link, (shared["file_id"],))
    await _age(world)
    await _stored(world, "s-not-written-yet", "new.txt")
    assert await action.propose_gone_chat_files(world.manager) is None
    assert _requests(world.session) == []


async def test_a_chat_id_that_cannot_be_looked_up_keeps_its_files(world):
    stored = await _stored(world, "s-gone", "odd.txt")
    await _sql(world.manager, "UPDATE conversation_files SET session_id = 'a/b'")
    await _age(world)
    assert stored and await action.propose_gone_chat_files(world.manager) is None


async def test_a_chat_with_only_a_legacy_transcript_keeps_its_files(world, monkeypatch):
    await _left_behind(world)
    monkeypatch.setattr(gone_chats, "legacy_transcript_file", lambda session_id: Path(session_id))
    assert await action.propose_gone_chat_files(world.manager) is None


async def test_without_a_single_chat_file_nothing_is_reported(world):
    await _left_behind(world)
    (world.chats.folder / "s-kept_chat.json").unlink()
    assert await action.propose_gone_chat_files(world.manager) is None, "the folder is missing, not every chat deleted"
    world.chats.folder.rmdir()
    assert await action.propose_gone_chat_files(world.manager) is None


async def test_a_folder_with_only_the_older_chat_names_is_not_taken_to_be_missing(world):
    await _left_behind(world)
    (world.chats.folder / "s-kept_chat.json").rename(world.chats.folder / "chat_s-kept.json")
    assert await action.propose_gone_chat_files(world.manager)
    await _decide(world, "approve")
    assert await _live(world) == {"kept.txt"}


async def test_nobody_is_asked_twice_and_a_refusal_stands(world):
    await _left_behind(world)
    assert await action.propose_gone_chat_files(world.manager)
    assert await action.propose_gone_chat_files(world.manager) is None
    await _decide(world, "reject")
    assert await action.propose_gone_chat_files(world.manager) is None
    assert len(_requests(world.session)) == 1
    assert len(await _live(world)) == 3
    assert (_CLEANUP, "denied") in [(o, k["result"]) for o, k in world.chain.audited]


async def test_what_does_not_fit_in_one_request_is_named_in_the_next(world, monkeypatch):
    await _left_behind(world)
    monkeypatch.setattr(action, "_MAX_LISTED", 1)
    assert await action.propose_gone_chat_files(world.manager)
    assert "1 more are asked for after this request." in world.session.approval.description
    assert await action.propose_gone_chat_files(world.manager)
    named = [file_id for request in _requests(world.session) for file_id in request.context["files"]]
    assert len(named) == len(set(named)) == 2


async def test_a_yes_removes_the_named_files_and_no_others(world):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    world.manager._invalidate_session_cache.reset_mock()  # storing the files dropped the cached lists too
    await _decide(world, "approve")

    assert await _live(world) == {"kept.txt"}
    assert _bytes_of(world) == {b"kept.txt"}
    dropped = {call.args[0] for call in world.manager._invalidate_session_cache.await_args_list}
    assert {"s-gone", "s-gone-2"} <= dropped, "a cached list would still offer the files"
    assert [entry[:2] for entry in world.audit] == [(_CLEANUP, "attempted"), (_CLEANUP, "success")]
    assert world.audit[0][2]["user_id"] == "root"
    gone = {files["a.txt"]["file_id"], files["bb.txt"]["file_id"]}
    assert (set(world.audit[1][2]["removed"]), world.audit[1][2]["kept"]) == (gone, {})
    comments = [o.body for o in world.session.added if isinstance(o, ApprovalComment)]
    assert any("2 of 2 files are removed." in body for body in comments)


async def test_a_file_that_a_chat_uses_by_then_stays(world):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    world.chats.write("s-gone")
    await _decide(world, "approve")

    assert await _live(world) == {"a.txt", "kept.txt"}
    assert world.audit[-1][2]["kept"] == {files["a.txt"]["file_id"]: "a chat uses it"}
    comments = [o.body for o in world.session.added if isinstance(o, ApprovalComment)]
    assert any("- a.txt (5 B, chat s-gone): a chat uses it" in body for body in comments)


async def test_a_file_changed_or_linked_after_the_request_stays(world):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    first, second = files["a.txt"]["file_id"], files["bb.txt"]["file_id"]
    await _sql(world.manager, "UPDATE conversation_files SET file_hash = 'other' WHERE file_id = ?", (first,))
    link = "INSERT INTO session_file_associations (session_id, file_id) VALUES ('s-not-written-yet', ?)"
    await _sql(world.manager, link, (second,))
    await _decide(world, "approve")
    assert await _live(world) == {"a.txt", "bb.txt", "kept.txt"}
    assert world.audit[-1][2]["kept"] == {
        first: "its content was changed after the request",
        second: "a chat was given it a short time ago",
    }


async def test_a_chat_file_that_cannot_be_looked_at_is_there(world, monkeypatch):
    """A failed ``stat`` reads as "no such file" in the lookups; the name in the folder does not."""
    await _left_behind(world)
    world.chats.write("s-gone")
    world.chats.write("s-gone-2")
    monkeypatch.setattr(world.chats, "session_exists", AsyncMock(return_value=False))
    assert await action.propose_gone_chat_files(world.manager) is None


async def test_a_folder_that_cannot_be_read_removes_nothing(world, monkeypatch):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)

    def unreadable(_directory):
        raise PermissionError("folder")

    monkeypatch.setattr(gone_chats, "_names", unreadable)
    with pytest.raises(PermissionError):
        await gone_chat.gone_chat_files(world.manager, lambda: world.chats)
    await _decide(world, "approve")
    assert len(await _live(world)) == 3
    assert set(world.audit[-1][2]["kept"].values()) == {"the chats cannot be looked up at the moment"}


async def test_a_yes_while_the_chat_folder_is_missing_removes_nothing(world):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    (world.chats.folder / "s-kept_chat.json").unlink()
    await _decide(world, "approve")
    assert len(await _live(world)) == 3
    assert set(world.audit[-1][2]["kept"].values()) == {"no chat file can be found at the moment"}


async def test_a_removal_that_stops_halfway_names_the_file_it_marked(world, monkeypatch):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    monkeypatch.setattr(action, "remove_approved_file", AsyncMock(side_effect=OSError("disk")))
    await _decide(world, "approve")
    assert [entry[:2] for entry in world.audit] == [(_CLEANUP, "attempted"), (_CLEANUP, "failed")]
    first = files["a.txt"]["file_id"]
    assert world.audit[-1][2] == {"removed": [], "kept": {first: action._CONTENT_LEFT}}
    assert _bytes_of(world) == {b"a.txt", b"bb.txt", b"kept.txt"}


async def test_a_removal_stopped_while_it_marks_names_the_file(world, monkeypatch):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    monkeypatch.setattr(action, "mark_gone_chat_file", AsyncMock(side_effect=OSError("disk")))
    await _decide(world, "approve")
    assert world.audit[-1][2] == {"removed": [], "kept": {files["a.txt"]["file_id"]: action._UNFINISHED}}


async def test_without_an_audit_entry_nothing_is_removed(world):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    world.audit_ok = False
    await _decide(world, "approve")
    assert len(await _live(world)) == 3 and len(_bytes_of(world)) == 3
    assert [entry[:2] for entry in world.audit] == [(_CLEANUP, "attempted")], "it stopped at the entry, not before"


def _on_disk(world, content: bytes) -> Path:
    (path,) = [p for p in world.manager.storage_dir.rglob("*") if p.is_file() and p.read_bytes() == content]
    return path


def _comments(world) -> list[str]:
    return [o.body for o in world.session.added if isinstance(o, ApprovalComment)]


async def test_bytes_that_differ_from_the_approved_content_stay_although_the_record_does_not_say_so(world):
    files = await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    await asyncio.to_thread(_on_disk(world, b"a.txt").write_bytes, b"newer")
    await _decide(world, "approve")

    assert await _live(world) == {"a.txt", "kept.txt"}
    assert _bytes_of(world) == {b"newer", b"kept.txt"}
    assert world.audit[-1][2]["kept"] == {files["a.txt"]["file_id"]: "its content was changed after the request"}


async def test_bytes_that_change_after_the_marking_are_not_unlinked(world, monkeypatch):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    marked = gone_chat.mark_gone_chat_file

    async def mark_then_change(manager, chats, look, file_id, approved_hash):
        reason = await marked(manager, chats, look, file_id, approved_hash)
        for path in await asyncio.to_thread(lambda: list(manager.storage_dir.rglob("*"))):
            if path.name.endswith("_a.txt"):
                await asyncio.to_thread(path.write_bytes, b"newer")
        return reason

    monkeypatch.setattr(action, "mark_gone_chat_file", mark_then_change)
    await _decide(world, "approve")
    assert b"newer" in _bytes_of(world)


async def test_a_transcript_folder_that_went_away_after_the_request_keeps_every_file(world):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    world.transcripts.rmdir()
    await _decide(world, "approve")
    assert len(await _live(world)) == 3
    assert set(world.audit[-1][2]["kept"].values()) == {"the folder of older transcripts is missing now"}


async def test_a_server_without_a_transcript_folder_says_so_and_can_still_remove(world):
    world.transcripts.rmdir()
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    assert world.session.approval.context["transcripts"] == "missing"
    assert "folder of older chat transcripts does not exist" in world.session.approval.description
    await _decide(world, "approve")
    assert await _live(world) == {"kept.txt"}


async def test_the_folders_are_listed_once_for_a_run(world, monkeypatch):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    listed = Mock(side_effect=gone_chats._names)
    monkeypatch.setattr(gone_chats, "_names", listed)
    await _decide(world, "approve")
    assert listed.call_count == 2, "the chat folder and the transcript folder"


async def test_no_request_is_raised_while_an_approved_one_runs(world, monkeypatch):
    """The run holds the lock that every proposer takes first."""
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    steps = []

    @asynccontextmanager
    async def locked(name):
        steps.append(f"lock {name}")
        yield
        steps.append("unlock")

    async def remove(*_args):
        steps.append("remove")

    monkeypatch.setattr(action, "no_proposal_while", locked)
    monkeypatch.setattr(action, "_remove_each", remove)
    await _decide(world, "approve")
    assert steps == [f"lock {action.ACTION}", "remove", "unlock"]


async def test_a_missing_outcome_entry_is_said_on_the_approval(world):
    await _left_behind(world)
    await action.propose_gone_chat_files(world.manager)
    world.outcome_ok = False
    await _decide(world, "approve")
    assert any("audit entry for this outcome" in body for body in _comments(world))


async def test_the_sweep_of_the_server_raises_the_request(world, monkeypatch):
    await _left_behind(world)
    monkeypatch.setattr("services.scheduler_toggles.is_scheduler_enabled", AsyncMock(return_value=True))
    app = SimpleNamespace(state=SimpleNamespace(conversation_file_manager=world.manager))
    await scheduler.ConversationFileCleanupScheduler(app, poll_interval=60)._tick()
    assert world.session.approval.context["action"] == action.ACTION


async def test_only_an_admin_decides_and_no_route_can_create_it(world):
    assert is_server_only_action(action.ACTION) and action_needs_elevated_approver(action.ACTION)
