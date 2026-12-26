# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two operator scripts that got past their config lookup in #21570 do the work they report on."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.testkit.module_loader import load_module_from_path

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(relative: str):
    path = _SCRIPTS / relative
    return load_module_from_path(f"{path.stem}_21570", path)


def test_the_encryption_migration_finds_both_chat_filename_formats(tmp_path, monkeypatch):
    script = _load("utilities/migrate_encryption.py")
    for name in ("s1_chat.json", "chat_s2.json", "other.json", "s3_chat.json.lock"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    migrator = script.ChatEncryptionMigrator(dry_run=True)
    monkeypatch.setattr(migrator, "get_chats_directory", lambda: str(tmp_path))
    seen: list[str] = []
    monkeypatch.setattr(migrator, "migrate_file", lambda path: seen.append(Path(path).name) or True)
    assert migrator.migrate_all_chats() is True
    assert sorted(seen) == ["chat_s2.json", "s1_chat.json"]
    assert migrator.stats["total_files"] == 2


class _Manager:
    """Stands in for ChatHistoryManager: "encrypts" to a fixed text."""

    result = ""

    def _encrypt_data(self, data: dict) -> str:
        return self.result


def _migrate_one(tmp_path, monkeypatch, encrypted: str):
    script = _load("utilities/migrate_encryption.py")
    chat = tmp_path / "s1_chat.json"
    chat.write_text('{"messages": []}', encoding="utf-8")
    chat.chmod(0o640)
    service = SimpleNamespace(is_encrypted=lambda content: content == "ciphertext")
    monkeypatch.setattr(script, "get_encryption_service", lambda: service)
    monkeypatch.setattr(_Manager, "result", encrypted)
    monkeypatch.setattr(script, "ChatHistoryManager", _Manager)
    migrator = script.ChatEncryptionMigrator(create_backup=False)
    return migrator.migrate_file(str(chat)), migrator.stats, chat


def _record_inode_before(monkeypatch, tmp_path) -> dict[str, int]:
    """The chat's inode as it is when the owner is set, that is before the replace."""
    seen: dict[str, int] = {}
    monkeypatch.setattr(
        os, "chown", MagicMock(side_effect=lambda *_: seen.update(inode=(tmp_path / "s1_chat.json").stat().st_ino))
    )
    return seen


def _report_owner(monkeypatch, path: Path, uid: int, gid: int) -> None:
    """Make *path* alone report this owner, so it differs from every file the test process creates."""
    real_stat = Path.stat

    def stat(self, **kwargs):
        result = real_stat(self, **kwargs)
        return os.stat_result((*result[:4], uid, gid, *result[6:10])) if self == path else result

    monkeypatch.setattr(Path, "stat", stat)


def test_the_encryption_migration_replaces_the_file_and_keeps_its_owner_and_mode(tmp_path, monkeypatch):
    owner = (os.getuid() + 1, os.getgid() + 2)
    _report_owner(monkeypatch, tmp_path / "s1_chat.json", *owner)
    before = _record_inode_before(monkeypatch, tmp_path)
    done, stats, chat = _migrate_one(tmp_path, monkeypatch, "ciphertext")
    assert chat.stat().st_ino != before["inode"], "replaced, not written in place"
    ((target, uid, gid),) = [call.args for call in os.chown.call_args_list]
    assert Path(target) != chat, "the owner is set on the new file before it takes the chat's place"
    assert (uid, gid) == owner, "the original's owner, not the new file's"
    assert (done, stats["migrated"], chat.read_text(encoding="utf-8")) == (True, 1, "ciphertext")
    assert chat.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["s1_chat.json"]


def test_a_chat_whose_owner_cannot_be_kept_is_left_unchanged(tmp_path, monkeypatch):
    seen = _record_inode_before(monkeypatch, tmp_path)
    record = os.chown.side_effect

    def refuse(*args):
        record(*args)
        raise PermissionError

    os.chown.side_effect = refuse
    done, stats, chat = _migrate_one(tmp_path, monkeypatch, "ciphertext")
    assert (done, stats["migrated"], stats["errors"]) == (False, 0, 1)
    assert (chat.read_text(encoding="utf-8"), chat.stat().st_ino) == ('{"messages": []}', seen["inode"])
    assert [p.name for p in tmp_path.iterdir()] == ["s1_chat.json"], "no temp file is left behind"


@pytest.mark.parametrize(("options", "code"), [([], 1), (["--dry-run"], 1), (["--force"], 2)])
def test_the_migration_stops_before_any_file_when_encryption_is_disabled(monkeypatch, options, code):
    """``--force`` used to run it anyway; argparse now rejects the option with code 2."""
    script = _load("utilities/migrate_encryption.py")
    migrator = MagicMock()
    monkeypatch.setattr(script, "is_encryption_enabled", lambda: False)
    monkeypatch.setattr(script, "ChatEncryptionMigrator", migrator)
    monkeypatch.setattr(sys, "argv", ["migrate_encryption.py", *options])
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert stopped.value.code == code
    migrator.assert_not_called()


def test_a_chat_that_was_not_encrypted_is_an_error_and_is_left_unchanged(tmp_path, monkeypatch):
    done, stats, chat = _migrate_one(tmp_path, monkeypatch, '{"messages": [], "rewritten": true}')
    assert (done, stats["migrated"], stats["errors"]) == (False, 0, 1)
    assert chat.read_text(encoding="utf-8") == '{"messages": []}'


class _KnowledgeBase:
    async def initialize(self) -> bool:
        return True

    async def search(self, query: str, top_k: int) -> list[dict]:
        return [{"content": query}] * top_k

    async def get_stats(self) -> dict:
        return {}


def test_the_documentation_check_passes_when_the_searches_find_results(monkeypatch):
    """The searches used to start a second loop inside the running one, so every one of them failed."""
    script = _load("analysis/test_kb_documentation.py")
    monkeypatch.setitem(sys.modules, "knowledge_base", SimpleNamespace(KnowledgeBase=_KnowledgeBase))
    # The factory keeps the one instance in the process (#18122): start without one, and put its state back after.
    monkeypatch.setattr("knowledge_factory._knowledge_base_instance", None)
    monkeypatch.setattr("knowledge_factory._last_kb_init_failure", 0.0)
    monkeypatch.setattr("knowledge_factory._adopt_in_this_process", True)
    assert asyncio.run(script.test_documentation_search()) is True
