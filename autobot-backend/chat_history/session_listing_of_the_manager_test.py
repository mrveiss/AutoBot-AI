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
from services.conversation_export import _sessions_to_export


class _Manager(ChatHistoryManager):
    """The real composition over a directory of the test, without configuration, Redis or keys."""

    def __init__(self, directory) -> None:
        self._directory = str(directory)
        self.encryption_enabled = False
        self.max_session_files = 0  # a clean-up during the listing would remove every old-style file

    def _get_chats_directory(self) -> str:
        return self._directory


def _store(directory, filename: str, name: str) -> None:
    (directory / filename).write_text(json.dumps({"name": name, "messages": []}), encoding="utf-8")


async def test_the_full_listing_names_every_stored_session(tmp_path) -> None:
    _store(tmp_path, "a_chat.json", "A")
    _store(tmp_path, "b_chat.json", "B")
    listed = await _Manager(tmp_path).list_sessions()
    assert {(s["chatId"], s["name"]) for s in listed} == {("a", "A"), ("b", "B")}


async def test_the_instance_wide_export_reads_that_listing(tmp_path) -> None:
    _store(tmp_path, "a_chat.json", "A")
    listed = await _sessions_to_export(_Manager(tmp_path), None, True)
    assert [s["chatId"] for s in listed] == ["a"]


async def test_listing_removes_no_session_file(tmp_path) -> None:
    _store(tmp_path, "chat_old.json", "old")
    listed = await _Manager(tmp_path).list_sessions()
    assert [s["chatId"] for s in listed] == ["old"]
    assert (tmp_path / "chat_old.json").exists()


async def test_a_missing_directory_is_created_and_lists_nothing(tmp_path) -> None:
    missing = tmp_path / "chats"
    assert await _Manager(missing).list_sessions() == []
    assert missing.is_dir()
