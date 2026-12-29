# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The composed manager lists the stored sessions, and listing removes none (#20981).

The listing mixin asked its own ``_ensure_chats_directory_exists`` whether the directory was there. In the composed
class the session mixin's method of the same name answers first, and it returns nothing, so every full listing was
empty. A test of the mixin alone cannot see that, so these use ``ChatHistoryManager``.
"""

import json

from chat_history import ChatHistoryManager
from services.conversation_export import export_all_conversations_json


class _Manager(ChatHistoryManager):
    """The real composition over a directory of the test, without configuration, Redis or keys."""

    def __init__(self, directory) -> None:
        self._directory = str(directory)
        self.encryption_enabled = False
        self.max_session_files = 0  # a clean-up during the listing would remove every old-style file

    def _get_chats_directory(self) -> str:
        return self._directory


def _store(directory, filename: str, name: str, **fields) -> None:
    (directory / filename).write_text(json.dumps({"name": name, "messages": [], **fields}), encoding="utf-8")


def _damage(directory, filename: str) -> None:
    (directory / filename).write_text("not json", encoding="utf-8")


async def test_the_full_listing_names_every_stored_session(tmp_path) -> None:
    _store(tmp_path, "a_chat.json", "A")
    _store(tmp_path, "b_chat.json", "B")
    listed = await _Manager(tmp_path).list_sessions()
    assert {(s["chatId"], s["name"]) for s in listed} == {("a", "A"), ("b", "B")}


async def test_a_chat_stored_under_both_names_is_its_current_file_once(tmp_path) -> None:
    """The backfill acts on this list: the old file's title must not speak for a chat that is saved since."""
    _store(tmp_path, "chat_a.json", "old title")
    _store(tmp_path, "a_chat.json", "current title")
    manager = _Manager(tmp_path)
    assert [(s["chatId"], s["name"]) for s in await manager.list_sessions()] == [("a", "current title")]
    assert [s["chatId"] for s in await manager.list_sessions_fast()] == ["a"]
    assert await manager.list_session_ids() == [{"chatId": "a"}]


async def test_an_id_that_begins_like_the_old_naming_stays_a_chat_of_its_own(tmp_path) -> None:
    _store(tmp_path, "chat_alpha_chat.json", "with the prefix in its id")
    _store(tmp_path, "alpha_chat_chat.json", "with the ending in its id")
    listed = await _Manager(tmp_path).list_sessions()
    assert {s["chatId"] for s in listed} == {"chat_alpha", "alpha_chat"}


async def test_an_unusable_date_does_not_empty_the_listing(tmp_path) -> None:
    for name, modified in (("a", None), ("b", 5), ("c", "2026-01-01")):
        _store(tmp_path, f"{name}_chat.json", name, last_modified=modified)
    assert {s["chatId"] for s in await _Manager(tmp_path).list_sessions()} == {"a", "b", "c"}


async def test_the_instance_wide_export_holds_every_chat_and_names_an_unreadable_one(tmp_path) -> None:
    _store(tmp_path, "a_chat.json", "A")
    _store(tmp_path, "chat_a.json", "old")
    _damage(tmp_path, "b_chat.json")
    archive = json.loads(await export_all_conversations_json(_Manager(tmp_path), all_users=True))
    assert [c["session_id"] for c in archive["conversations"]] == ["a"]
    assert archive["conversation_count"] == 1 and archive["unreadable_conversations"] == ["b"]


async def test_a_chat_without_a_message_list_does_not_cost_the_export_its_others(tmp_path) -> None:
    _store(tmp_path, "a_chat.json", "A", messages=None)
    _store(tmp_path, "b_chat.json", "B")
    archive = json.loads(await export_all_conversations_json(_Manager(tmp_path), all_users=True))
    assert {c["session_id"]: c["message_count"] for c in archive["conversations"]} == {"a": 0, "b": 0}


async def test_listing_removes_no_session_file(tmp_path) -> None:
    _store(tmp_path, "chat_old.json", "old")
    listed = await _Manager(tmp_path).list_sessions()
    assert [s["chatId"] for s in listed] == ["old"]
    assert (tmp_path / "chat_old.json").exists()


async def test_a_missing_directory_is_created_and_lists_nothing(tmp_path) -> None:
    missing = tmp_path / "chats"
    assert await _Manager(missing).list_sessions() == []
    assert missing.is_dir()
