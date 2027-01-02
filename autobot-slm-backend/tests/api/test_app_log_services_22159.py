# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The application-log service list is the node's own registry, read from the real table (#22159).

It used to be a fixed list of names, so a service that ran on the node but was not on it (ai-stack,
npu-worker, tts-worker) was refused as unknown. Same harness as
``test_discovered_service_names_19005.py``: the real ORM and an in-memory database.
"""

from __future__ import annotations

import secrets
import sys
import types
from datetime import timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_auth_import import load_real_auth  # noqa: E402
from _real_orm_import import REAL_MODULES, import_modules_with_real_orm, real_modules_swapped  # noqa: E402

_auth = load_real_auth(secrets.token_hex(32))


async def _real_get_db():  # never called: the routes get the session directly
    yield None


_fake_db = types.ModuleType("services.database")
_fake_db.get_db = _real_get_db
_fake_db.db_service = None

with patch.dict(sys.modules, {"services.auth": _auth, "services.database": _fake_db}):
    (_api,) = import_modules_with_real_orm(import_names=("api.app_logs",))

_db = REAL_MODULES["models.database"]
with real_modules_swapped():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

_UNITS = {
    "n-core": ["autobot-backend", "autobot-celery", "nginx"],
    "n-ai": ["autobot-ai-stack", "autobot-npu-worker", "autobot-tts-worker", "ollama"],
    "n-new": [],
}


@pytest.fixture
async def session():
    with real_modules_swapped():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(_db.Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    async with maker() as db:
        for node_id, units in _UNITS.items():
            db.add(_db.Node(node_id=node_id, hostname=node_id, ip_address="node.example.test", status="online"))
            db.add_all(_db.Service(node_id=node_id, service_name=unit) for unit in units)
        await db.commit()
        yield db
    await engine.dispose()


async def _listed(session, node_id: str) -> list[str]:
    return (await _api.get_app_log_services(db=session, _={}, node_id=node_id)).services


async def test_each_node_lists_its_own_services(session):
    assert await _listed(session, "n-core") == ["backend", "celery"]
    assert await _listed(session, "n-ai") == ["ai-stack", "npu-worker", "tts-worker"]
    assert await _listed(session, "n-new") == []


async def test_an_unknown_node_is_not_a_node_without_services(session):
    for ask in (_listed(session, "n-gone"), _api._get_app_logs_core(session, "n-gone", "backend")):
        with pytest.raises(HTTPException) as refused:
            await ask
        assert refused.value.status_code == 404


async def test_a_log_is_read_only_on_a_node_that_has_the_service(session):
    tail = AsyncMock(return_value=["a line"])
    with (
        patch.object(_api, "_require_online_node", AsyncMock()),
        patch.object(_api, "_tail_app_log_file", tail),
        patch.object(_api, "_node_time_zone", AsyncMock(return_value=timezone.utc)),
    ):
        response = await _api._get_app_logs_core(session, "n-ai", "tts-worker")
        assert [entry.message for entry in response.entries] == ["a line"]
        assert tail.await_args.args[1] == "tts-worker-error.log"

        with pytest.raises(HTTPException) as refused:
            await _api._get_app_logs_core(session, "n-core", "tts-worker")
        assert refused.value.status_code == 400
        assert tail.await_count == 1
