# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Deleting a chat with its files transferred: real chat history, real file manager, real route (#24161)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from api import chat_memory_cleanup, chat_sessions, chat_sessions_delete_files
from api.chat_memory_cleanup_test import SID, _chat, world  # noqa: F401 -- fixture
from conversation_file_manager import ConversationFileManager
from exceptions import ResourceNotFoundError, ValidationError
from security.session_posture import SessionPosture
from tests.conftest import load_real_auth_middleware

_REAL_SESSION_CLEANUP = chat_sessions._perform_all_session_cleanup  # ``world`` replaces it
_USER = {"username": "root", "user_id": "u-root", "role": "admin"}


@pytest_asyncio.fixture
async def chat(world, tmp_path, monkeypatch):  # noqa: F811
    """A stored chat holding two files, with temporary transfer destinations."""
    files = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    files._initialize_schema()
    monkeypatch.setattr(files, "_get_redis_sessions", AsyncMock(side_effect=RedisConnectionError("down")))
    kb = SimpleNamespace(add_document=AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr("conversation_file_transfer.shared_root", lambda: tmp_path / "shared")
    monkeypatch.setattr("conversation_file_transfer.get_knowledge_base_async", AsyncMock(return_value=kb))
    auth = _auth_stubs(monkeypatch)
    monkeypatch.setattr(chat_sessions, "_perform_all_session_cleanup", _REAL_SESSION_CLEANUP)
    for name in (
        "_cleanup_terminal_sessions",
        "_cleanup_knowledge_base_facts",
        "_cleanup_chat_knowledge_context",
        "dispose_session_transcript",
    ):
        monkeypatch.setattr(chat_sessions, name, AsyncMock(return_value={}))
    await _chat(world, SID)
    ids = {}
    for name in ("one.txt", "two.txt"):
        stored = await files.add_file(SID, name.encode(), name, mime_type="text/plain", uploaded_by="root")
        ids[name] = stored["file_id"]
    return SimpleNamespace(world=world, files=files, kb=kb, auth=auth, ids=ids, tmp=tmp_path)


def _auth_stubs(monkeypatch) -> SimpleNamespace:
    """Who is signed in, and the two stores the transfer rule reads; the rule itself is the route's own.

    Under pytest ``auth_middleware`` is a stub whose admin gate refuses nobody, so the gate is the real one.
    """
    real = load_real_auth_middleware()
    auth = SimpleNamespace(
        caller=AsyncMock(return_value=_USER),
        check_file_permissions=AsyncMock(return_value=(True, _USER)),
        ownership=AsyncMock(return_value={}),
    )
    monkeypatch.setattr(real, "resolve_human_user", auth.caller)
    monkeypatch.setattr(real, "admit_opted_in_service", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_sessions_delete_files, "check_admin_permission", real.check_admin_permission)
    monkeypatch.setattr("auth_rbac.audit_role_denied", MagicMock())
    monkeypatch.setattr(chat_sessions_delete_files, "resolve_human_user", auth.caller)
    monkeypatch.setattr("api.conversation_files.get_auth_middleware", lambda: auth)
    monkeypatch.setattr("api.conversation_files.validate_session_ownership", auth.ownership)
    return auth


async def _delete(chat, file_action: str, manager: str = "real", **options) -> dict:
    request = MagicMock()
    files = chat.files if manager == "real" else None
    request.app.state = SimpleNamespace(conversation_file_manager=files, context={})
    response = await chat_sessions.delete_session.__wrapped__(
        SID,
        request,
        ownership={"authorized": True, "reason": "owner_match"},
        file_action=file_action,
        file_options=json.dumps(options) if options else None,
    )
    return json.loads(response.body)["data"]


def _stored_chat(chat) -> bool:
    return any(SID in path.name for path in chat.world.chats.iterdir())


def _live(chat) -> list:
    connection = sqlite3.connect(chat.tmp / "files.db")
    try:
        sql = "SELECT original_filename FROM conversation_files WHERE is_deleted = 0 ORDER BY 1"
        return [row[0] for row in connection.execute(sql)]
    finally:
        connection.close()


async def _refused(chat, file_action: str, status: int, **options):
    with pytest.raises(HTTPException) as refusal:
        await _delete(chat, file_action, **options)
    assert refusal.value.status_code == status
    assert _stored_chat(chat)
    return refusal.value.detail


@pytest.mark.parametrize("file_action", ["transfer_shared", "transfer_kb"])
@pytest.mark.asyncio
async def test_every_file_is_moved_and_then_the_chat_is_deleted(chat, file_action):
    data = await _delete(chat, file_action)
    assert data["file_handling"] == {
        "files_handled": True,
        "action_taken": file_action,
        "files_transferred": 2,
        "files_failed": 0,
    }
    assert not _stored_chat(chat) and _live(chat) == []
    if file_action == "transfer_shared":
        assert sorted(path.name for path in (chat.tmp / "shared").iterdir()) == ["one.txt", "two.txt"]
    else:
        facts = [call.args[1] for call in chat.kb.add_document.await_args_list]
        assert [fact["owner_id"] for fact in facts] == ["u-root", "u-root"]
        assert not any("source_session_id" in fact for fact in facts)  # the key the chat's cleanup deletes by


@pytest.mark.parametrize(
    ("entered", "stored"), [(["billing", "2026"], ["billing", "2026"]), ([], ["conversation_archive"])]
)
@pytest.mark.asyncio
async def test_the_names_entered_for_the_knowledge_base_are_the_files_tags(chat, monkeypatch, entered, stored):
    transfer = AsyncMock(wraps=chat.files.transfer_session_files)
    monkeypatch.setattr(chat.files, "transfer_session_files", transfer)
    await _delete(chat, "transfer_kb", tags=entered)
    assert transfer.await_args.kwargs["tags"] == stored
    assert [call.args[1]["tags"] for call in chat.kb.add_document.await_args_list] == [stored, stored]


@pytest.mark.parametrize("file_options", ["[]", "null", '"text"', "1", "{"])
def test_options_that_are_no_object_are_refused(file_options):
    with pytest.raises(ValidationError):
        chat_sessions._validate_delete_session_params(SID, "transfer_kb", file_options)


@pytest.mark.asyncio
async def test_one_failure_keeps_the_chat_names_the_file_and_another_folder_finishes(chat):
    (chat.tmp / "shared").mkdir()
    await asyncio.to_thread((chat.tmp / "shared" / "two.txt").write_text, "someone else's", encoding="utf-8")
    detail = await _refused(chat, "transfer_shared", 409)
    assert (detail["code"], detail["files"], detail["originals_kept"]) == ("chat_files_kept", ["two.txt"], [])
    assert "another folder" in detail["message"] and "exists" not in detail["message"]
    assert _live(chat) == ["two.txt"]
    await _delete(chat, "transfer_shared", target_path="again")
    assert not _stored_chat(chat) and _live(chat) == []


@pytest.mark.asyncio
async def test_a_source_kept_because_it_changed_is_named_apart(chat, monkeypatch):
    remove = chat.files._remove_moved_source

    async def edit_then_remove(session_id, file_id, *rest):
        if file_id == chat.ids["one.txt"]:
            await chat.files.update_file_content(session_id, file_id, "saved in between")
        await remove(session_id, file_id, *rest)

    monkeypatch.setattr(chat.files, "_remove_moved_source", edit_then_remove)
    detail = await _refused(chat, "transfer_shared", 409)
    assert (detail["files"], detail["originals_kept"]) == ([], ["one.txt"])
    assert _live(chat) == ["one.txt"]


@pytest.mark.asyncio
async def test_a_file_added_while_the_others_were_moved_keeps_the_chat(chat, monkeypatch):
    transfer = chat.files.transfer_session_files

    async def transfer_then_upload(*args, **kwargs):
        result = await transfer(*args, **kwargs)
        await chat.files.add_file(SID, b"late", "late.txt", mime_type="text/plain", uploaded_by="root")
        return result

    monkeypatch.setattr(chat.files, "transfer_session_files", transfer_then_upload)
    assert (await _refused(chat, "transfer_shared", 409))["files"] == ["late.txt"]
    assert _live(chat) == ["late.txt"]


@pytest.mark.parametrize("fails", ["memory_store", "chat_delete"])
@pytest.mark.asyncio
async def test_a_delete_refused_after_the_transfer_succeeds_on_the_second_try(chat, monkeypatch, fails):
    owner, name = (chat_memory_cleanup, "_delete_verbatim")
    if fails == "chat_delete":
        owner, name = (chat.world.manager, "delete_session")
    real = getattr(owner, name)
    monkeypatch.setattr(owner, name, AsyncMock(side_effect=RuntimeError("down")))
    with pytest.raises(HTTPException if fails == "memory_store" else Exception):
        await _delete(chat, "transfer_shared")
    assert _stored_chat(chat) and _live(chat) == []
    monkeypatch.setattr(owner, name, real)
    assert (await _delete(chat, "transfer_shared"))["file_handling"]["files_transferred"] == 0
    assert not _stored_chat(chat)


@pytest.mark.asyncio
async def test_a_second_delete_waits_and_is_not_told_that_files_could_not_be_moved(chat, monkeypatch):
    moved, go = asyncio.Event(), asyncio.Event()
    transfer = chat.files.transfer_session_files

    async def transfer_then_wait(*args, **kwargs):
        result = await transfer(*args, **kwargs)
        if not moved.is_set():  # only the first waits, so a second delete that is not queued runs to its end
            moved.set()
            await go.wait()
        return result

    monkeypatch.setattr(chat.files, "transfer_session_files", transfer_then_wait)
    first = asyncio.create_task(_delete(chat, "transfer_shared"))
    await asyncio.wait_for(moved.wait(), 10)
    second = asyncio.create_task(_delete(chat, "transfer_shared"))
    await asyncio.wait({second}, timeout=0.5)
    waited = not second.done()
    go.set()
    assert (await first)["file_handling"]["files_transferred"] == 2
    with pytest.raises(ResourceNotFoundError):
        await second
    assert waited


@pytest.mark.asyncio
async def test_a_database_error_is_not_read_as_no_files(chat, monkeypatch):
    monkeypatch.setattr(chat.files, "_get_session_file_ids", AsyncMock(side_effect=sqlite3.OperationalError("x")))
    await _refused(chat, "transfer_shared", 500)
    assert _live(chat) == ["one.txt", "two.txt"]


@pytest.mark.parametrize("file_action", ["transfer_shared", "transfer_kb"])
@pytest.mark.asyncio
async def test_an_ordinary_owner_may_not_transfer_and_nothing_moves(chat, file_action):
    chat.auth.caller.return_value = {**_USER, "role": "user"}
    await _refused(chat, file_action, 403)
    assert _live(chat) == ["one.txt", "two.txt"] and not (chat.tmp / "shared").exists()
    chat.kb.add_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_administrator_needs_the_upload_permission_and_strict_ownership(chat):
    chat.auth.check_file_permissions.return_value = (False, _USER)
    await _refused(chat, "transfer_shared", 403)
    assert chat.auth.check_file_permissions.await_args.args[1] == "upload"
    assert _live(chat) == ["one.txt", "two.txt"]
    chat.auth.check_file_permissions.return_value = (True, _USER)
    await _delete(chat, "transfer_shared")
    assert chat.auth.ownership.await_args.args[0] == SID
    assert chat.auth.ownership.await_args.kwargs["posture"] is SessionPosture.STRICT


@pytest.mark.asyncio
async def test_a_transfer_without_a_file_manager_keeps_the_chat(chat):
    with pytest.raises(HTTPException) as refusal:
        await _delete(chat, "transfer_kb", manager="none")
    assert refusal.value.status_code == 503 and _stored_chat(chat)


@pytest.mark.asyncio
async def test_the_delete_files_option_is_unchanged(chat):
    data = await _delete(chat, "delete")
    assert data["file_handling"] == {"files_handled": True, "action_taken": "delete", "files_deleted": 2}
    assert not _stored_chat(chat) and _live(chat) == []
    chat.auth.check_file_permissions.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failure_after_the_original_was_removed_does_not_keep_the_chat(chat, monkeypatch):
    log = chat.files._log_access

    async def fail_on_delete(file_id, access_type, *args, **kwargs):
        if access_type == "delete":
            raise sqlite3.OperationalError("locked")
        await log(file_id, access_type, *args, **kwargs)

    monkeypatch.setattr(chat.files, "_log_access", fail_on_delete)
    await _delete(chat, "transfer_shared")
    assert not _stored_chat(chat) and _live(chat) == []


@pytest.mark.asyncio
async def test_an_original_still_in_the_chat_is_named_when_no_error_was_recorded(chat, monkeypatch):
    monkeypatch.setattr(chat.files, "delete_file", AsyncMock(return_value=False))
    detail = await _refused(chat, "transfer_shared", 409)
    assert (detail["files"], sorted(detail["originals_kept"])) == ([], ["one.txt", "two.txt"])


@pytest.mark.parametrize("file_action", ["transfer_shared", "delete"])
@pytest.mark.asyncio
async def test_an_upload_that_arrives_during_the_delete_is_refused_and_stores_nothing(chat, monkeypatch, file_action):
    marks = chat.world.tombstones  # what the delete writes, and the upload reads
    chat.world.manager.redis_client = SimpleNamespace(
        set=lambda key, *_a, **_k: marks.add(key), delete=lambda *_k: None, zrem=lambda *_a: None
    )
    purge, uploads = chat_memory_cleanup._delete_verbatim, []

    async def upload_meanwhile(session_id):
        if not uploads:
            uploads.append(asyncio.create_task(chat.files.upload_file(SID, "late.txt", b"late", "u-root")))
            await asyncio.wait(uploads, timeout=0.5)
        return await purge(session_id)

    monkeypatch.setattr(chat_memory_cleanup, "_delete_verbatim", upload_meanwhile)
    await _delete(chat, file_action)
    with pytest.raises(HTTPException) as refusal:
        await uploads[0]
    assert refusal.value.status_code == 404
    assert _live(chat) == []
    await chat.files.upload_file("a-new-chat", "first.txt", b"first", "u-root")  # no record yet: stored
    assert _live(chat) == ["first.txt"]
