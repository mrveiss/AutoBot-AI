# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The conversation-file routes against the REAL ConversationFileManager (#20225).

The route module called ``upload_file``, ``get_file_info``, ``delete_file`` and ``transfer_files``,
which the manager did not define, and every test mocked the manager, so none saw it. Here the manager
is real (real SQLite, a temp storage dir); only identity, the owner store, the Redis cache (down) and
the two transfer destinations' external services are faked. Each route is exercised end to end.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from api.conversation_files_owner_upload_20133_test import _ADMIN, _ALICE, world  # noqa: F401 -- fixture
from conversation_file_manager import ConversationFileManager
from conversation_file_route_api import SOURCE_CHANGED

_BODY = b"hello from the real manager\n"
_SESSION = "s-real"


@pytest.fixture
def real(world, tmp_path, monkeypatch):  # noqa: F811
    """``world`` with the mock manager replaced by a real one on real SQLite."""
    manager = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    manager._initialize_schema()
    monkeypatch.setattr(manager, "_get_redis_sessions", AsyncMock(side_effect=RedisConnectionError("down")))
    world.app.state.conversation_file_manager = manager
    world.real = manager
    world.db = tmp_path / "files.db"
    world.tmp = tmp_path
    world.owner = "alice"
    return world


def _upload(w, name="notes.txt", body=_BODY):
    w.user = dict(_ALICE)
    return w.client.post(f"/api/conversation/{_SESSION}/upload", files={"file": (name, body, "text/plain")})


def _seed(w, name="notes.txt", body=_BODY) -> str:
    """Store a file through the manager itself, so a route is tested on its own (not behind the upload)."""
    stored = asyncio.run(w.real.add_file(_SESSION, body, name, mime_type="text/plain", uploaded_by="alice"))
    return stored["file_id"]


def _as_admin(w):
    w.user = dict(_ADMIN)
    return w


def _rows(w, sql, args=()):
    conn = sqlite3.connect(w.db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def test_upload_stores_the_file_on_disk_and_in_the_db_with_a_valid_response(real):
    response = _upload(real)
    assert response.status_code == 200, response.text
    info = response.json()["file_info"]
    assert (info["filename"], info["original_filename"], info["size"], info["uploaded_by"]) == (
        "notes.txt",
        "notes.txt",
        len(_BODY),
        "u-alice",
    )
    assert info["session_id"] == _SESSION and "file_path" not in info
    on_disk = [p for p in (real.tmp / "storage").rglob("*") if p.is_file()]
    assert [p.read_bytes() for p in on_disk] == [_BODY]
    assert _rows(real, "SELECT file_id, uploaded_by, file_size FROM conversation_files") == [
        (info["file_id"], "u-alice", len(_BODY))
    ]


def test_a_duplicate_upload_in_the_same_session_dedups_and_its_access_log_is_written(real):
    first = _upload(real).json()["file_info"]
    second = _upload(real, "again.txt")
    assert second.status_code == 200, second.text
    assert second.json()["file_info"]["file_id"] == first["file_id"]
    assert _rows(real, "SELECT COUNT(*) FROM conversation_files") == [(1,)]
    logged = _rows(real, "SELECT access_metadata FROM file_access_log WHERE file_id = ?", (first["file_id"],))
    assert sum('"deduplication": true' in (row[0] or "") for row in logged) == 1, logged  # the dedup write landed


def test_list_returns_the_stored_file_as_valid_file_info(real):
    _seed(real)
    response = _as_admin(real).client.get(f"/api/conversation/{_SESSION}/list")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total_files"], body["total_size"]) == (1, len(_BODY))
    assert (body["files"][0]["filename"], body["files"][0]["uploaded_by"]) == ("notes.txt", "alice")
    assert "file_path" not in body["files"][0]


def test_download_returns_the_stored_bytes(real):
    file_id = _seed(real)
    response = _as_admin(real).client.get(f"/api/conversation/{_SESSION}/download/{file_id}")
    assert response.status_code == 200, response.text
    assert response.content == _BODY


def test_preview_returns_the_text_without_a_server_path(real):
    file_id = _seed(real)
    response = _as_admin(real).client.get(f"/api/conversation/{_SESSION}/preview/{file_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["preview_available"], body["preview_content"]) == (True, _BODY.decode())
    assert "file_path" not in body["file_info"]


def test_a_file_of_another_session_is_not_found(real):
    file_id = _seed(real)
    real.owner = "alice"
    response = _as_admin(real).client.get(f"/api/conversation/other-session/download/{file_id}")
    assert response.status_code == 404


def test_delete_removes_it_from_the_conversation(real):
    file_id = _seed(real)
    admin = _as_admin(real)
    response = admin.client.delete(f"/api/conversation/{_SESSION}/files/{file_id}")
    assert response.status_code == 200, response.text
    assert admin.client.get(f"/api/conversation/{_SESSION}/list").json()["total_files"] == 0
    assert admin.client.get(f"/api/conversation/{_SESSION}/download/{file_id}").status_code == 404
    assert admin.client.delete(f"/api/conversation/{_SESSION}/files/{file_id}").status_code == 404
    types = [r[0] for r in _rows(real, "SELECT access_type FROM file_access_log WHERE file_id = ?", (file_id,))]
    assert "delete" in types


@pytest.fixture
def destinations(real, monkeypatch):
    """The two transfer destinations: a temp shared root and a recording knowledge base."""
    kb = SimpleNamespace(add_document=AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr("conversation_file_transfer.shared_root", lambda: real.tmp / "shared")
    monkeypatch.setattr("conversation_file_transfer.get_knowledge_base_async", AsyncMock(return_value=kb))
    (real.tmp / "shared").mkdir()
    real.kb = kb
    return real


def _transfer(w, file_id, destination, **extra):
    body = {"file_ids": [file_id], "destination": destination, **extra}
    return _as_admin(w).client.post(f"/api/conversation/{_SESSION}/transfer", json=body)


def test_transfer_copy_to_shared_leaves_the_conversation_file(destinations):
    file_id = _seed(destinations)
    response = _transfer(destinations, file_id, "shared", target_path="docs", copy=True)
    assert response.status_code == 200, response.text
    assert (response.json()["total_transferred"], response.json()["total_failed"]) == (1, 0)
    assert (destinations.tmp / "shared" / "docs" / "notes.txt").read_bytes() == _BODY
    assert destinations.client.get(f"/api/conversation/{_SESSION}/list").json()["total_files"] == 1


def test_transfer_move_to_shared_removes_it_from_the_conversation(destinations):
    file_id = _seed(destinations)
    assert _transfer(destinations, file_id, "shared").json()["total_transferred"] == 1
    assert (destinations.tmp / "shared" / "notes.txt").read_bytes() == _BODY
    assert destinations.client.get(f"/api/conversation/{_SESSION}/list").json()["total_files"] == 0


def test_transfer_to_shared_refuses_a_path_outside_the_shared_root(destinations):
    file_id = _seed(destinations)
    body = _transfer(destinations, file_id, "shared", target_path="../../escape", copy=True).json()
    assert (body["total_transferred"], body["total_failed"]) == (0, 1)
    assert not (destinations.tmp / "escape").exists()


def test_transfer_to_the_knowledge_base_ingests_the_text(destinations):
    file_id = _seed(destinations)
    response = _transfer(destinations, file_id, "kb", tags=["t1"], copy=True)
    assert response.status_code == 200, response.text
    assert response.json()["total_transferred"] == 1
    content, metadata = destinations.kb.add_document.await_args.args[:2]
    assert content == _BODY.decode() and metadata["tags"] == ["t1"] and metadata["source"] == "notes.txt"


def test_transfer_of_an_unknown_file_is_reported_failed_not_raised(destinations):
    body = _transfer(destinations, "no-such-file", "shared").json()
    assert (body["total_transferred"], body["total_failed"]) == (0, 1)
    assert body["failed_files"][0]["file_id"] == "no-such-file"


def _kb_info(**over):
    info = {"file_path": "", "original_filename": "n.txt", "session_id": _SESSION, "file_id": "f1"}
    return {**info, **over}


def _run_to_kb(tmp_path, monkeypatch, owner_id, **over):
    import conversation_file_transfer as transfer

    path = tmp_path / "n.txt"
    path.write_text("body", encoding="utf-8")
    kb = SimpleNamespace(add_document=AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr(transfer, "get_knowledge_base_async", AsyncMock(return_value=kb))
    info = _kb_info(file_path=str(path), **over)
    asyncio.run(transfer._to_knowledge_base(info, None, "root", owner_id))
    return kb


def test_a_kb_transfer_owns_the_fact_by_the_verified_caller_never_the_file_uploader(tmp_path, monkeypatch):
    kb = _run_to_kb(tmp_path, monkeypatch, "root", uploaded_by="victim")
    metadata = kb.add_document.call_args.args[1]
    assert (metadata["owner_id"], metadata["visibility"]) == ("root", "private")


def test_a_kb_transfer_with_no_resolvable_owner_is_refused_not_made_public(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="no resolvable owner"):
        _run_to_kb(tmp_path, monkeypatch, None, uploaded_by="victim")


def _route_metadata(w, file_id, user_dict):
    body = {"file_ids": [file_id], "destination": "kb", "copy": True}
    w.user = dict(user_dict)
    response = w.client.post(f"/api/conversation/{_SESSION}/transfer", json=body)
    assert response.status_code == 200, response.text
    return w.kb.add_document.await_args.args[1]


def test_the_route_ignores_a_file_creator_named_by_the_request_body(destinations):
    """An agent file's ``uploaded_by`` is the body's ``agent_name`` (conversation_files.py create route)."""
    file_id = _seed(destinations)
    destinations.db_set_uploaded_by = None
    for row_sql in ("UPDATE conversation_files SET uploaded_by = 'victim'",):
        conn = sqlite3.connect(destinations.db)
        conn.execute(row_sql)
        conn.commit()
        conn.close()
    metadata = _route_metadata(destinations, file_id, _ADMIN)
    assert (metadata["owner_id"], metadata["visibility"]) == ("root", "private")


def test_the_route_owns_by_the_id_the_read_side_compares_when_the_token_has_a_user_id_claim(destinations):
    file_id = _seed(destinations)
    metadata = _route_metadata(destinations, file_id, {**_ADMIN, "user_id": "uid-7"})
    assert metadata["owner_id"] == "uid-7"


def test_the_transfer_runs_in_a_caller_write_scope(destinations):
    from knowledge.write_scope import current_caller_write

    seen = []

    async def record(*args, **kwargs):
        seen.append(current_caller_write())
        return {"status": "success"}

    destinations.kb.add_document = record
    file_id = _seed(destinations)
    destinations.user = dict(_ADMIN)
    assert _transfer(destinations, file_id, "kb", copy=True).status_code == 200
    assert seen and seen[0].user_id is None or seen[0].role == "admin"
    assert seen[0].role == "admin"


@pytest.mark.parametrize("user_dict", [_ADMIN, {**_ADMIN, "user_id": "uid-7"}])
def test_only_the_owner_reads_the_transferred_fact_through_the_real_search_filter(destinations, user_dict):
    from knowledge.ownership import KnowledgeOwnership
    from knowledge.search_filters import extract_user_context_from_request, filter_search_results_by_permission

    file_id = _seed(destinations)
    metadata = _route_metadata(destinations, file_id, user_dict)
    results = [{"id": file_id, "metadata": metadata}]
    manager = KnowledgeOwnership(redis_client=None)

    async def visible_to(user):
        uid, org, groups = extract_user_context_from_request(user)
        return await filter_search_results_by_permission(results, uid, org, groups, manager)

    assert asyncio.run(visible_to(user_dict)) == results
    assert asyncio.run(visible_to({"username": "mallory", "role": "user"})) == []
    assert asyncio.run(visible_to({"username": "mallory", "role": "user", "user_id": "uid-9"})) == []


@pytest.mark.parametrize("copy", [True, False])
def test_a_kb_transfer_names_the_principal_id_not_the_username(destinations, copy):
    """#22338: the fact's ``uploaded_by``, and a move's delete entry, name who transferred."""
    file_id = _seed(destinations)
    assert _transfer(destinations, file_id, "kb", copy=copy).json()["total_transferred"] == 1
    assert destinations.kb.add_document.await_args.args[1]["uploaded_by"] == "u-root"
    deleted_by = _rows(destinations, "SELECT accessed_by FROM file_access_log WHERE access_type = 'delete'")
    assert deleted_by == ([] if copy else [("u-root",)])


def test_the_delete_route_logs_who_deleted(real):
    file_id = _seed(real)
    assert _as_admin(real).client.delete(f"/api/conversation/{_SESSION}/files/{file_id}").status_code == 200
    assert _rows(real, "SELECT accessed_by FROM file_access_log WHERE access_type = 'delete'") == [("u-root",)]


def _copy(w, file_id, **body) -> str:
    response = _as_admin(w).client.post(f"/api/conversation/{_SESSION}/files/{file_id}/copy", json=body)
    assert response.status_code == 200, response.text
    return response.json()["file_info"]["file_id"]


def _names(w) -> dict:
    listed = _as_admin(w).client.get(f"/api/conversation/{_SESSION}/list").json()["files"]
    return {f["file_id"]: f["filename"] for f in listed}


def _text(w, file_id) -> bytes:
    return w.client.get(f"/api/conversation/{_SESSION}/download/{file_id}").content


@pytest.mark.parametrize("changed", [0, 1])
def test_a_copy_is_a_file_of_its_own_and_editing_renaming_or_deleting_either_leaves_the_other(real, changed):
    source = _seed(real)
    pair = [source, _copy(real, source, new_filename="second.txt")]
    mine, other = pair[changed], pair[1 - changed]
    assert mine != other and _names(real) == {source: "notes.txt", pair[1]: "second.txt"}
    other_name = _names(real)[other]
    url = f"/api/conversation/{_SESSION}/files/{mine}"
    assert real.client.put(f"{url}/content", json={"content": "edited"}).status_code == 200
    assert real.client.put(f"{url}/rename", json={"new_filename": "renamed.txt"}).status_code == 200
    assert (_text(real, mine), _text(real, other)) == (b"edited", _BODY)
    assert _names(real)[other] == other_name
    assert real.client.delete(url).status_code == 200
    assert _names(real) == {other: other_name} and _text(real, other) == _BODY


def test_a_copy_has_the_default_name_and_logs_the_copy_its_source_and_the_copier(real):
    source = _seed(real)
    copied = _copy(real, source)
    assert _names(real)[copied] == "Copy of notes.txt"
    (row,) = _rows(
        real, "SELECT file_id, accessed_by, access_metadata FROM file_access_log WHERE access_type = 'reference'"
    )
    assert row[:2] == (copied, "u-root") and json.loads(row[2])["copied_from"] == source
    assert _rows(real, "SELECT uploaded_by, quota_owner FROM conversation_files WHERE file_id = ?", (copied,)) == [
        ("u-root", "root")
    ]


def test_an_upload_after_a_copy_dedupes_onto_the_oldest_file_still_held(real):
    source = _seed(real)
    copied = _copy(real, source)
    assert _upload(real).json()["file_info"]["file_id"] == source
    assert _as_admin(real).client.delete(f"/api/conversation/{_SESSION}/files/{source}").status_code == 200
    assert _upload(real).json()["file_info"]["file_id"] == copied
    assert _rows(real, "SELECT COUNT(*) FROM conversation_files") == [(2,)]


def _edit_after_sending(w, monkeypatch, file_id, content):
    """Save an edit between the transfer of *file_id* and the removal of its source."""
    remove = w.real._remove_moved_source

    async def edit_then_remove(*args):
        await w.real.update_file_content(_SESSION, file_id, content)
        await remove(*args)

    monkeypatch.setattr(w.real, "_remove_moved_source", edit_then_remove)


@pytest.mark.parametrize("destination", ["shared", "kb"])
def test_a_move_keeps_a_source_edited_after_it_was_sent_and_says_so(destinations, monkeypatch, destination):
    file_id = _seed(destinations)
    _edit_after_sending(destinations, monkeypatch, file_id, "saved in between")
    out = _transfer(destinations, file_id, destination).json()
    assert (out["total_transferred"], out["total_failed"]) == (1, 0)
    assert out["transferred_files"][0]["source_delete_error"] == SOURCE_CHANGED
    assert "sent_sha256" not in out["transferred_files"][0]
    assert _text(destinations, file_id) == b"saved in between"


def test_a_move_to_the_knowledge_base_removes_an_unchanged_source_with_windows_newlines(destinations):
    file_id = _seed(destinations, body=b"one\r\ntwo\r\n")
    entry = _transfer(destinations, file_id, "kb").json()["transferred_files"][0]
    assert "source_delete_error" not in entry and file_id not in _names(destinations)
    assert destinations.kb.add_document.await_args.args[0] == "one\ntwo\n"
