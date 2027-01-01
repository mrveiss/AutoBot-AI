# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Key files and skill trees are read and written in a thread (#24525)."""

import os
import threading

import pytest

from services.terminal_secrets_service import SessionKeyState, TerminalSecretsService


@pytest.mark.asyncio
async def test_a_key_file_is_written_and_removed_off_the_loop(tmp_path, monkeypatch):
    service = TerminalSecretsService()
    threads: list[int] = []
    monkeypatch.setattr(service, "_check_passphrase_required", lambda _p: threads.append(threading.get_ident()))

    async def _no_fingerprint(_path):
        return None

    monkeypatch.setattr(service, "_get_key_fingerprint", _no_fingerprint)
    info = await service._prepare_ssh_key({"name": "k", "value": "material"}, str(tmp_path))

    with open(info.key_path, encoding="utf-8") as fh:
        assert fh.read() == "material\n"
    assert os.stat(info.key_path).st_mode & 0o777 == 0o600
    assert threads and threading.get_ident() not in threads

    remove = service._remove_key_files
    removing: list[int] = []

    def _remove(session_id, state):
        removing.append(threading.get_ident())
        remove(session_id, state)

    monkeypatch.setattr(service, "_remove_key_files", _remove)
    service._sessions["s"] = SessionKeyState(session_id="s", keys=[info], temp_dir=str(tmp_path))
    await service.cleanup_session_keys("s")

    assert not os.path.exists(info.key_path)
    assert removing and threading.get_ident() not in removing
