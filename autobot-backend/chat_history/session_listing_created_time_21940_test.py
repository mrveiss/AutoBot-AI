# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#21940: a listed session's createdAt comes from its stored data, never from the file's change time."""

import json
import os
import time

import pytest

from chat_history.session_listing import SessionListingMixin


class _Manager(SessionListingMixin):
    def __init__(self, chats_directory: str):
        self._chats_directory = chats_directory

    def _get_chats_directory(self) -> str:
        return self._chats_directory


def _write(tmp_path, chat_id: str, data: dict) -> None:
    (tmp_path / f"{chat_id}_chat.json").write_text(json.dumps(data), encoding="utf-8")


async def _created(tmp_path, chat_id: str) -> str:
    sessions = await _Manager(str(tmp_path)).list_sessions_fast()
    return next(s["createdAt"] for s in sessions if s["id"] == chat_id)


@pytest.mark.asyncio
async def test_stored_created_time_wins_over_a_newer_ctime(tmp_path):
    _write(tmp_path, "a", {"name": "A", "created_time": "2026-07-01T10:00:00+00:00", "messages": []})
    os.chmod(tmp_path / "a_chat.json", 0o600)  # a chmod/chown bumps st_ctime to now
    assert os.stat(tmp_path / "a_chat.json").st_ctime > time.time() - 60
    assert await _created(tmp_path, "a") == "2026-07-01T10:00:00+00:00"


@pytest.mark.asyncio
async def test_earliest_message_timestamp_when_no_stored_created_time(tmp_path):
    msgs = [{"timestamp": "2026-07-03T00:00:00+00:00"}, {"timestamp": "2026-07-02T00:00:00+00:00"}]
    _write(tmp_path, "b", {"name": "B", "messages": msgs})
    assert await _created(tmp_path, "b") == "2026-07-02T00:00:00+00:00"


@pytest.mark.asyncio
async def test_filesystem_time_is_the_last_resort_and_not_ctime(tmp_path):
    _write(tmp_path, "c", {"name": "C", "messages": []})
    path = tmp_path / "c_chat.json"
    old = time.time() - 86400 * 30
    os.utime(path, (old, old))
    stat = os.stat(path)
    got = await _created(tmp_path, "c")
    assert got.startswith(time.strftime("%Y-%m-%d", time.gmtime(getattr(stat, "st_birthtime", None) or stat.st_mtime)))
