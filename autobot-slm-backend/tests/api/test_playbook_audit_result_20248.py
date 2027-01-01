# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20248: a request's result is written to its own audit row and to no other (a real in-memory database)."""

import asyncio
import contextlib
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from _real_orm_import import build_real_modules, real_modules_swapped  # noqa: E402

pytest.importorskip("aiosqlite")

_REAL = build_real_modules(("models.database",))
_access = importlib.import_module("services.playbook_access")
with real_modules_swapped(_REAL):
    from sqlalchemy import select, update  # noqa: E402
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

_Log = _REAL["models.database"].SlmNodeAuditLog


async def _two_rows_after_recording_the_first() -> dict:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    async with engine.begin() as connection:
        await connection.run_sync(_Log.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine (test-local)

    @contextlib.asynccontextmanager
    async def session():
        async with maker() as db:
            yield db
            await db.commit()

    async with session() as db:
        for log_id in ("mine", "other"):
            db.add(_Log(log_id=log_id, category="authorization", action="playbook_token_presented", success=False))
    database = SimpleNamespace(db_service=SimpleNamespace(session=session))
    with patch.dict(sys.modules, {"services.database": database}), patch.object(_access, "update", update):
        await _access.record_playbook_result("mine", 200)
    async with session() as db:
        rows = (await db.execute(select(_Log))).scalars().all()
    await engine.dispose()
    return {row.log_id: (row.response_status, row.success) for row in rows}


def test_the_result_goes_to_the_row_of_that_request_only() -> None:
    with real_modules_swapped(_REAL):
        rows = asyncio.run(_two_rows_after_recording_the_first())
    assert rows == {"mine": (200, True), "other": (None, False)}
