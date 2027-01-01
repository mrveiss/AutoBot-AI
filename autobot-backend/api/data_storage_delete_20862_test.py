# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The admin delete-conversation route removes chat files through the locked delete (#20862)."""

import asyncio
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api import conversation_delete_audit, data_storage, data_storage_cleanup_audit
from api.schemas_chat_memory import MemoryCleanupResult
from chat_history import session_lease as lease_mod
from chat_history.file_io import FileIOMixin
from chat_history.security import SecurityMixin
from chat_history.session import SessionMixin
from chat_history.session_lease import SessionLeaseTimeout, StaleGenerationError
from security.session_owner_errors import SessionOwnerUnreadable
from testkit.async_bounds import bound_async_tests
from tests.helpers._audit_double import AuditDouble, unwritable_attempt

_HELD_FOR_MS = 60_000  # outlives the test wait
_THREAD_WAIT_S = 5
_CLIENT = SimpleNamespace(host="198.51.100.7")


def _request(marked=0) -> SimpleNamespace:
    """A request whose app marks *marked* attachments of any chat, or raises it."""
    outcome = {"side_effect": marked} if isinstance(marked, Exception) else {"return_value": marked}
    attachments = SimpleNamespace(delete_session_files=AsyncMock(**outcome))
    state = SimpleNamespace(conversation_file_manager=attachments)
    return SimpleNamespace(client=_CLIENT, app=SimpleNamespace(state=state))


_REQUEST = _request()


def _plant(path) -> None:
    path.write_text("log", encoding="utf-8")


def _content(path) -> bytes:
    return path.read_bytes()


class _Manager(SessionMixin, SecurityMixin, FileIOMixin):
    def __init__(self, directory: str):
        self._directory = directory
        self.redis_client = None
        self.encryption_enabled = False
        self.max_messages = 10000
        self.max_session_files = 1000
        self._counter_lock = threading.Lock()
        self._session_save_counter = 0
        self.memory_graph = None
        self.memory_graph_enabled = False

    def _get_chats_directory(self) -> str:
        return self._directory

    async def _init_memory_graph(self) -> None:
        return None

    async def _cleanup_old_session_files(self) -> None:
        return None


@pytest.fixture()
def route(tmp_path, monkeypatch):
    chats = tmp_path / "chats"
    chats.mkdir()
    manager = _Manager(str(chats))
    monkeypatch.setattr(data_storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_storage, "get_chat_history_manager", lambda request: manager)
    nothing = MemoryCleanupResult().model_dump()  # #23894: the memory stores are tested apart
    monkeypatch.setattr("api.chat_memory_cleanup.purge_chat_memory", AsyncMock(return_value=nothing))
    for audited in (conversation_delete_audit, data_storage_cleanup_audit):
        monkeypatch.setattr(audited, "request_actor", AsyncMock(return_value="admin-1"))
    return chats, manager


@pytest.fixture(autouse=True)
def trail():
    """The durable audit writes of the route, in order."""
    audit = AuditDouble()
    with audit.patch():
        yield audit


async def test_the_route_deletes_the_chat_and_transcript_through_the_manager(route):
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    _plant(chats / "c1_terminal_transcript.txt")
    result = await data_storage.delete_conversation("c1", _REQUEST, None)
    assert sorted(result["files_deleted"]) == ["c1_chat.json", "c1_terminal_transcript.txt"]
    assert not (chats / "c1_chat.json").exists()


async def test_the_route_looks_for_files_where_the_manager_keeps_them(route, tmp_path, monkeypatch):
    chats, manager = route
    monkeypatch.setattr(data_storage, "DATA_DIR", tmp_path / "elsewhere")  # not the manager's directory
    await manager.save_session("c9", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    result = await data_storage.delete_conversation("c9", _REQUEST, None)
    assert result["files_deleted"] == ["c9_chat.json"] and not (chats / "c9_chat.json").exists()


@pytest.mark.parametrize("name", ["chat_c8.json", "c8_terminal.log"])
async def test_a_conversation_with_only_a_legacy_chat_or_a_terminal_log_is_reported_deleted(route, name):
    chats, manager = route
    _plant(chats / name)
    result = await data_storage.delete_conversation("c8", _REQUEST, None)  # not a 404 for data just removed
    assert result["files_deleted"] == [name] and result["success"] is True and not (chats / name).exists()


async def test_the_route_waits_for_the_session_lease_and_does_not_delete_around_it(
    route, monkeypatch, fake_session_lease
):
    chats, manager = route
    await manager.save_session("c2", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    monkeypatch.setattr(lease_mod, "CHAT_LEASE_WAIT_S", 0.2)
    holder = fakeredis.aioredis.FakeRedis(server=fake_session_lease, decode_responses=True)
    await holder.set(lease_mod.CHAT_LEASE_KEY_PREFIX + "c2", "backend-2-1:save_session:aa", px=_HELD_FOR_MS)
    with pytest.raises(SessionLeaseTimeout) as err:  # re-raised for the app-wide 409 handler, holder named
        await data_storage.delete_conversation("c2", _REQUEST, None)
    assert err.value.holder == "backend-2-1:save_session:aa"
    assert (chats / "c2_chat.json").exists()


async def test_the_route_lets_a_stale_generation_reach_the_app_wide_handler(route, monkeypatch):
    chats, manager = route

    async def _stale(session_id, *args, **kwargs):
        raise StaleGenerationError(session_id, 1, 2)

    monkeypatch.setattr(manager, "delete_session", _stale)
    with pytest.raises(StaleGenerationError):
        await data_storage.delete_conversation("c3", _REQUEST, None)


# -- the audit rows of the admin override (#21988) -----------------------------------------------------------------


async def test_a_delete_leaves_an_attempted_and_a_success_row_naming_who_what_and_whose(route, trail):
    chats, manager = route
    said = "the words of the chat"
    await manager.save_session(
        "c1", messages=[{"sender": "user", "text": said, "timestamp": "t"}], metadata={"owner": "bob"}
    )
    await data_storage.delete_conversation("c1", _REQUEST, None)
    attempted, done = trail.events
    assert trail.results == ["attempted", "success"] and done.metadata["attempt_id"] == attempted.id
    for event in trail.events:
        assert (event.action, event.actor_id, event.resource_id) == ("session.delete", "admin-1", "c1")
        assert event.ip_address == "198.51.100.7" and event.metadata["details"]["owner"] == "bob"
        assert said not in str(event.to_dict())
    assert "files_deleted" not in attempted.metadata["details"]
    assert done.metadata["details"]["files_deleted"] == ["c1_chat.json"]


async def test_the_delete_is_refused_when_the_attempt_cannot_be_recorded(route, trail):
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    before = _content(chats / "c1_chat.json")
    trail.written = unwritable_attempt
    with pytest.raises(HTTPException) as refused:
        await data_storage.delete_conversation("c1", _REQUEST, None)
    assert refused.value.status_code == 503 and _content(chats / "c1_chat.json") == before
    assert trail.results == ["attempted"]


async def test_a_file_that_stays_is_a_failed_row(route, trail, monkeypatch):
    chats, manager = route
    _plant(chats / "c1_chat.json")
    monkeypatch.setattr(manager, "get_session_owner", AsyncMock(side_effect=SessionOwnerUnreadable("c1")))
    monkeypatch.setattr(manager, "delete_session", AsyncMock(return_value=False))
    result = await data_storage.delete_conversation("c1", _REQUEST, None)
    assert result["success"] is False and trail.results == ["attempted", "failed"]
    assert trail.events[1].metadata["failure"] == "files_remain"
    assert trail.events[1].metadata["details"]["owner"] == conversation_delete_audit.OWNER_UNREADABLE


async def test_an_unknown_chat_is_a_404_and_a_failed_row(route, trail):
    with pytest.raises(HTTPException) as missing:
        await data_storage.delete_conversation("nope", _REQUEST, None)
    assert missing.value.status_code == 404
    assert trail.results == ["attempted", "failed"] and trail.events[1].metadata["failure"] == "not_found"


async def test_a_delete_that_raises_is_an_error_row(route, trail, monkeypatch):
    chats, manager = route
    monkeypatch.setattr(manager, "delete_session", AsyncMock(side_effect=StaleGenerationError("c3", 1, 2)))
    with pytest.raises(StaleGenerationError):
        await data_storage.delete_conversation("c3", _REQUEST, None)
    assert trail.results == ["attempted", "error"] and trail.events[1].metadata["failure"] == "StaleGenerationError"


async def test_the_attachments_go_with_the_chat_and_are_on_the_outcome_row(route, trail):
    """#24033: they stayed, and nobody could delete them once the chat was gone."""
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    request = _request(marked=2)
    result = await data_storage.delete_conversation("c1", request, None)
    request.app.state.conversation_file_manager.delete_session_files.assert_awaited_once_with("c1")
    assert result["success"] is True and trail.results == ["attempted", "success"]
    assert trail.details[1]["attachments_deleted"] == 2


@pytest.mark.parametrize("no_manager", [False, True])
async def test_attachments_that_stay_are_an_error_and_a_failed_row(route, trail, no_manager):
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    request = _request(marked=RuntimeError("the name of a file"))
    if no_manager:
        request.app.state.conversation_file_manager = None
    result = await data_storage.delete_conversation("c1", request, None)
    assert result["errors"] == [conversation_delete_audit.ATTACHMENTS_REMAIN] and result["success"] is False
    assert result["files_deleted"] == ["c1_chat.json"]
    assert trail.results == ["attempted", "failed"] and trail.events[1].metadata["failure"] == "attachments_remain"
    assert "the name of a file" not in str(trail.events[1].to_dict())


async def test_the_attachments_of_a_chat_that_is_gone_can_still_be_deleted(route, trail):
    result = await data_storage.delete_conversation("gone", _request(marked=1), None)  # not a 404
    assert result["success"] is True and result["files_deleted"] == []
    assert trail.results == ["attempted", "success"] and trail.details[1]["attachments_deleted"] == 1


async def test_a_cancel_waits_for_the_attachments_and_the_row_counts_them(route, trail):
    """#24033: the chat is gone by then, so a row that left them out would hide what was removed."""
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    started, go_on = asyncio.Event(), asyncio.Event()

    async def mark(_conversation_id):
        started.set()
        await go_on.wait()
        return 2

    request = _request(marked=0)
    request.app.state.conversation_file_manager.delete_session_files = mark
    delete = asyncio.create_task(data_storage.delete_conversation("c1", request, None))
    await started.wait()
    delete.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await delete
    assert trail.results == ["attempted", "error"] and trail.details[1]["attachments_deleted"] == 2


async def test_a_delete_that_stops_before_the_attachments_says_they_are_not_marked(route, trail, monkeypatch):
    _chats, manager = route
    monkeypatch.setattr(manager, "delete_session", AsyncMock(side_effect=StaleGenerationError("c1", 1, 2)))
    with pytest.raises(StaleGenerationError):
        await data_storage.delete_conversation("c1", _request(marked=2), None)
    assert trail.details[1]["attachments_deleted"] is None


async def test_the_attachments_are_marked_before_the_chat_can_be_created_again(route, trail):
    """#24033: after the lease a new chat of the same id may have files of its own."""
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    held = []

    async def mark(conversation_id):
        held.append(conversation_id in lease_mod._held.get({}))
        return 0

    request = _request()
    request.app.state.conversation_file_manager.delete_session_files = mark
    await data_storage.delete_conversation("c1", request, None)
    assert held == [True] and not (chats / "c1_chat.json").exists()


async def test_a_chat_that_stays_keeps_its_attachments(route, trail, monkeypatch):
    chats, manager = route
    _plant(chats / "c1_chat.json")
    monkeypatch.setattr(manager, "delete_session", AsyncMock(return_value=False))
    request = _request(marked=2)
    await data_storage.delete_conversation("c1", request, None)
    request.app.state.conversation_file_manager.delete_session_files.assert_not_awaited()


def test_size_and_cleanup_walks_leave_the_session_lock_sidecars_alone(tmp_path):
    (tmp_path / "a_chat.json").write_text("12345", encoding="utf-8")
    (tmp_path / "a_chat.json.lock").write_text("", encoding="utf-8")
    assert data_storage.get_dir_size(tmp_path) == (5, 1)
    done = data_storage_cleanup_audit.Removal()
    data_storage._scan_and_remove_files(tmp_path, None, False, done)
    assert done.files_removed == 1 and (tmp_path / "a_chat.json.lock").exists()


@pytest.mark.parametrize("category", ["chats", "./chats", "reports/../chats", "."])
async def test_a_bulk_cleanup_cannot_reach_the_chats(route, trail, category):
    """#21988: where the category folder is the chat store, it would remove every chat with no record and no lease."""
    chats, _ = route
    (chats.parent / "reports").mkdir()
    _plant(chats / "c1_chat.json")
    request = data_storage.StorageCleanupRequest(category=category, dry_run=False)
    with pytest.raises(HTTPException) as refused:
        await data_storage.cleanup_category(request, _REQUEST, None)
    assert refused.value.status_code in (400, 403) and _content(chats / "c1_chat.json") == b"log"


def _keep_chats_in(monkeypatch, directory) -> None:
    settings = {"data": {"chats_directory": str(directory)}}
    monkeypatch.setattr("chat_history.base.get_config_manager", lambda: settings)


@pytest.mark.parametrize("kept_in", ["reports", "reports/of/chats"])
async def test_a_bulk_cleanup_cannot_reach_chats_that_are_configured_to_be_elsewhere(route, monkeypatch, kept_in):
    chats, _ = route
    kept, other = chats.parent / kept_in, chats.parent / "security"
    kept.mkdir(parents=True)
    other.mkdir()
    _plant(kept / "c1_chat.json")
    _plant(other / "scan.json")
    _keep_chats_in(monkeypatch, kept)
    request = data_storage.StorageCleanupRequest(category="reports", dry_run=False)
    with pytest.raises(HTTPException) as refused:
        await data_storage.cleanup_category(request, _REQUEST, None)
    assert refused.value.status_code == 403 and _content(kept / "c1_chat.json") == b"log"
    request = data_storage.StorageCleanupRequest(category="security", dry_run=False)
    assert (
        await data_storage.cleanup_category(request, _REQUEST, None)
    ).files_removed == 1  # control: others are cleaned
    listed = {category.path: category for category in data_storage.get_storage_categories()}
    assert (listed["reports"].can_cleanup, listed["security"].can_cleanup) == (False, True), "nor is it offered"


async def test_the_backup_cleanup_cannot_remove_the_chat_directory(route, monkeypatch):
    chats, _ = route
    kept, old = chats.parent / "chats.backup", chats.parent / "reports.old"
    for directory in (kept, old):
        directory.mkdir()
        _plant(directory / "c1_chat.json")
    _keep_chats_in(monkeypatch, kept)
    result = await data_storage.cleanup_old_backups(_REQUEST, False, None)
    assert [found["name"] for found in result["directories_found"]] == ["reports.old"]
    assert _content(kept / "c1_chat.json") == b"log" and not old.exists()


async def test_a_file_removed_while_the_delete_is_cancelled_is_on_the_outcome_row(route, trail, monkeypatch):
    chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    started, release, remove = threading.Event(), threading.Event(), os.remove

    def _slow(path):
        started.set()
        release.wait(_THREAD_WAIT_S)
        remove(path)

    monkeypatch.setattr(os, "remove", _slow)
    delete = asyncio.create_task(data_storage.delete_conversation("c1", _REQUEST, None))
    assert await asyncio.to_thread(started.wait, _THREAD_WAIT_S)
    delete.cancel()
    for _turn in range(20):  # turns of the loop, not time: the thread is held until `release`
        await asyncio.sleep(0)
    assert not delete.done(), "it waits for the thread, which cannot be stopped"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await delete
    assert trail.results == ["attempted", "error"] and not (chats / "c1_chat.json").exists()
    assert trail.events[1].metadata["details"]["files_deleted"] == ["c1_chat.json"]


async def test_a_cancelled_delete_still_writes_its_outcome(route, trail, monkeypatch):
    _chats, manager = route
    await manager.save_session("c1", messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    started, release, written = asyncio.Event(), asyncio.Event(), asyncio.Event()
    write = conversation_delete_audit.record_control_outcome

    async def _slow(*args):
        started.set()
        await release.wait()
        try:
            return await write(*args)
        finally:
            written.set()

    monkeypatch.setattr(conversation_delete_audit, "record_control_outcome", _slow)
    delete = asyncio.create_task(data_storage.delete_conversation("c1", _REQUEST, None))
    await started.wait()
    delete.cancel()
    with pytest.raises(asyncio.CancelledError):
        await delete
    release.set()
    await written.wait()
    assert trail.results == ["attempted", "success"]


bound_async_tests(globals())  # no pytest-timeout in the repo: bound each test here
