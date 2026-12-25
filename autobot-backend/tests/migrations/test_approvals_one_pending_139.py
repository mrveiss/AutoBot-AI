# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""139 lets one pending proposal through per secret group and per stale-id batch, on real Postgres (#23552).

The unit tests beside the migration use SQLite with a stand-in hash. Only Postgres can say whether the typed
cutoff and ``jsonb_hash_extended`` are immutable enough for a partial index, and whether duplicates that are
already pending let the upgrade through with every row as it was (#17038).
"""

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

_PRE = "20261222_138"
_REV = "20261225_139"
_SECRET = {"action": "secret_duplicate_cleanup", "group_digest": "g"}
_CATEGORY = {"action": "category_stale_ids_drop", "category_id": "c", "fact_ids": ["f1", "f2"]}
_INDEXES = {"uq_approvals_pending_secret_duplicate_cleanup", "uq_approvals_pending_category_stale_ids"}


async def _run(url: str, sql: str, params: dict | None = None) -> list[dict]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params or {})
            return [dict(r) for r in result.mappings().all()] if result.returns_rows else []
    finally:
        await engine.dispose()


async def _propose(url: str, context: dict, *, hours_ago: int = 0, status: str = "pending") -> None:
    await _run(
        url,
        "INSERT INTO approvals (id, title, approval_type, status, context, created_at) VALUES "
        "(:id, 'cleanup', 'workflow_gate', :status, CAST(:context AS JSONB), now() - make_interval(hours => :ago))",
        {"id": uuid.uuid4(), "status": status, "context": json.dumps(context), "ago": hours_ago},
    )


async def _rows(url: str) -> list[dict]:
    return await _run(url, "SELECT * FROM approvals ORDER BY id")


async def _indexes(url: str) -> set[str]:
    rows = await _run(url, "SELECT indexname FROM pg_indexes WHERE tablename = 'approvals'")
    return {r["indexname"] for r in rows} & _INDEXES


def _alembic(url: str, *args: str) -> None:
    result = run_alembic(list(args), url)
    assert result.returncode == 0, result.stderr


async def test_one_pending_per_target_is_enforced_and_the_downgrade_lifts_it(fresh_db_url):
    _alembic(fresh_db_url, "upgrade", _REV)
    assert await _indexes(fresh_db_url) == _INDEXES

    for context in (_SECRET, _CATEGORY):
        await _propose(fresh_db_url, context)
        with pytest.raises(IntegrityError):
            await _propose(fresh_db_url, context)
        await _propose(fresh_db_url, context, status="rejected")  # a decided one does not count
    await _propose(fresh_db_url, {**_SECRET, "group_digest": "other"})
    await _propose(fresh_db_url, {**_CATEGORY, "fact_ids": ["f3"]})  # another batch of the same category

    _alembic(fresh_db_url, "downgrade", _PRE)
    assert await _indexes(fresh_db_url) == set()
    await _propose(fresh_db_url, _SECRET)


# Revision 006 makes the column TIMESTAMP, the model's create_all TIMESTAMPTZ; the cutoff is typed to match.
@pytest.mark.parametrize("column_type", ["TIMESTAMP", "TIMESTAMPTZ"])
async def test_pending_duplicates_let_the_upgrade_through_and_keep_every_row(fresh_db_url, column_type):
    _alembic(fresh_db_url, "upgrade", _PRE)
    await _run(fresh_db_url, f"ALTER TABLE approvals ALTER COLUMN created_at TYPE {column_type}")
    for context in (_SECRET, _CATEGORY):
        for hours_ago in (50, 49, 48):
            await _propose(fresh_db_url, context, hours_ago=hours_ago)
    before = await _rows(fresh_db_url)

    _alembic(fresh_db_url, "upgrade", _REV)

    assert await _rows(fresh_db_url) == before and len(before) == 6, "no approval may be changed or removed"
    assert await _indexes(fresh_db_url) == _INDEXES
    for context in (_SECRET, _CATEGORY):
        await _propose(fresh_db_url, context)  # the old rows are outside the index
        with pytest.raises(IntegrityError):
            await _propose(fresh_db_url, context)  # two new ones are not
