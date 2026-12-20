# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The propose route creates a request only and never rewrites a log (#23456, #17038)."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api import admin_log_env_override_purge as api
from services.log_env_override_scan_test import OLD, OTHER, SECRET

pytestmark = pytest.mark.asyncio


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path))
    (tmp_path / "backend.log").write_text(OTHER + OLD, encoding="utf-8")  # noqa: async_blocking_io
    return tmp_path


async def test_scan_returns_counts_only(logs):
    body = (await api.scan_logs()).model_dump()
    assert body["files"] == [{"name": "backend.log", "matches": 1}] and SECRET not in repr(body)


async def test_request_creates_pending_proposal_and_rewrites_nothing(logs, monkeypatch):
    seen = {}

    async def once(service, action, key, value, create, **_k):
        seen["context"] = await create(uuid.uuid4())
        return SimpleNamespace(id="id1", status="pending")

    class _Service:
        def __init__(self, _s):
            pass

        async def create_approval(self, **kw):
            return SimpleNamespace(id="id1", status="pending", **kw)

    async def proposed(*_a, **_k):
        seen["audited"] = True

    monkeypatch.setattr(api, "ApprovalGateService", _Service)
    monkeypatch.setattr(api, "create_proposal_once", once)
    monkeypatch.setattr(api, "record_cleanup_proposed", proposed)
    before = (logs / "backend.log").read_bytes()  # noqa: async_blocking_io
    out = await api.propose_log_purge(current_user={"user_id": "u"}, session=object())
    assert out.status == "pending" and out.action == "log_env_override_purge"
    assert seen["audited"] and seen["context"].context["files"] == [{"name": "backend.log", "matches": 1}]
    assert SECRET not in repr(seen["context"].context) and seen["context"].context["rotation"] == "manual"
    assert (logs / "backend.log").read_bytes() == before  # noqa: async_blocking_io


async def test_request_409_when_no_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path))
    (tmp_path / "a.log").write_text(OTHER, encoding="utf-8")  # noqa: async_blocking_io
    with pytest.raises(HTTPException) as err:
        await api.propose_log_purge(current_user={"user_id": "u"}, session=object())
    assert err.value.status_code == 409


async def test_scan_runs_off_the_event_loop_thread(logs, monkeypatch):
    import threading

    seen = []
    real = api.scan_log_files
    monkeypatch.setattr(api, "scan_log_files", lambda: seen.append(threading.get_ident()) or real())
    await api.scan_logs()
    assert seen and seen[0] != threading.get_ident()
