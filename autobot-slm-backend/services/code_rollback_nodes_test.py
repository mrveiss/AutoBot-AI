# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The rollback's fleet verification, against the real ``Node`` table in sqlite (#20214).

The suite stubs sqlalchemy and ``models.database``; a query is only worth testing against the real
ones, so this file swaps them in for the length of each test (``tests/api/_real_orm_import.py``).
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

from _service_stubs import real_orm_import

from services import code_rollback as cr
from services.rollback_commits import CommitInfo

TARGET = CommitInfo(commit="b" * 40, date="2026-10-01T10:00:00+00:00", subject="an earlier change")


_orm = real_orm_import()
_REAL = _orm.build_real_modules(("models.database",))


class _DbService:
    def __init__(self, maker):
        self._maker = maker

    @contextlib.asynccontextmanager
    async def session(self):
        async with self._maker() as session:
            yield session


async def _verify(tmp_path, versions: dict) -> SimpleNamespace:
    job = SimpleNamespace(status="completed", failure_reason=None)
    with _orm.real_modules_swapped(_REAL):
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from models.database import Base, Node

        url = f"sqlite+aiosqlite:///{tmp_path / 'nodes.db'}"
        engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
        async with maker() as session:
            session.add_all(
                Node(node_id=n, hostname=n, ip_address=f"10.0.0.{i}", code_version=v)
                for i, (n, v) in enumerate(versions.items(), 1)
            )
            await session.commit()
        try:
            await cr._verify_fleet_at_target(job, _DbService(maker), TARGET)
        finally:
            await engine.dispose()
    return job


async def test_a_node_off_the_target_fails_the_job(tmp_path):
    job = await _verify(tmp_path, {"n1": "x" * 40, "n2": TARGET.commit})
    assert job.status == "failed" and "1 node(s) are not confirmed on" in job.failure_reason


async def test_a_node_whose_version_was_never_written_is_not_confirmed(tmp_path):
    job = await _verify(tmp_path, {"n1": None, "n2": TARGET.commit})
    assert job.status == "failed" and "1 node(s) are not confirmed on" in job.failure_reason


async def test_every_node_on_the_target_keeps_the_job_completed(tmp_path):
    job = await _verify(tmp_path, {"n1": TARGET.commit, "n2": TARGET.commit})
    assert job.status == "completed"
