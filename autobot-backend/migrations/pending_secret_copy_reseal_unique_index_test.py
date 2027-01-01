# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20261228_142 allows one pending secret-copy removal and one pending field re-seal proposal."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from migrations.pending_unique import pending_where
from models import approval as model
from services import kb_cleanup_proposals
from services.env_secret_copies_action import ACTION as COPY_REMOVAL
from services.field_reseal_action import ACTION as FIELD_RESEAL
from testkit.pending_index_upgrade import (
    approvals_table,
    insert_pending,
    load_revision,
    row_created_at,
    run_upgrade,
    stored_rows,
)

_NAME = "20261228_142_approvals_pending_env_secret_copy_and_field_reseal_unique.py"
_COPY_INDEX = "uq_approvals_pending_env_secret_copy_removal"  # pragma: allowlist secret
_RESEAL_INDEX = "uq_approvals_pending_field_seal_reseal"
_INDEXES = ((_COPY_INDEX, COPY_REMOVAL), (_RESEAL_INDEX, FIELD_RESEAL))


def _insert(conn, row_id: int, action: str) -> None:
    insert_pending(conn, row_id, action, scope="all")


@pytest.fixture
def conn():
    with approvals_table() as connection:
        yield connection


def test_the_indexes_are_named_and_chained() -> None:
    mod = load_revision(_NAME)
    assert mod._INDEXES == _INDEXES
    assert (mod.revision, mod.down_revision) == ("20261228_142", "20261227_141")


def test_the_indexes_are_baseline_markers_of_their_revision() -> None:
    from migrations.baseline import INDEX_MARKERS

    assert INDEX_MARKERS["20261228_142"] == (("approvals", _COPY_INDEX), ("approvals", _RESEAL_INDEX))


def test_the_model_declares_what_the_migration_builds() -> None:
    assert (model.PENDING_ENV_SECRET_COPY_INDEX, model.PENDING_ENV_SECRET_COPY_WHERE) == (
        _COPY_INDEX,
        pending_where(COPY_REMOVAL),
    )
    assert (model.PENDING_FIELD_RESEAL_INDEX, model.PENDING_FIELD_RESEAL_WHERE) == (
        _RESEAL_INDEX,
        pending_where(FIELD_RESEAL),
    )


@pytest.mark.parametrize("index, action", _INDEXES)
def test_old_duplicates_stay_outside_the_index_and_no_row_changes(conn, monkeypatch, index, action) -> None:
    for row_id in (1, 2, 3):
        _insert(conn, row_id, action)
    before = stored_rows(conn)

    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)

    assert stored_rows(conn) == before
    assert set(predicates) == {_COPY_INDEX, _RESEAL_INDEX}
    assert predicates[index].endswith(f"AND created_at > TIMESTAMP '{row_created_at(3)}'")
    _insert(conn, 4, action)
    with pytest.raises(IntegrityError):
        _insert(conn, 5, action)


def test_without_duplicates_each_index_covers_every_pending_row(conn, monkeypatch) -> None:
    _insert(conn, 1, COPY_REMOVAL)
    _insert(conn, 2, FIELD_RESEAL)

    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)

    assert predicates == {index: pending_where(action) for index, action in _INDEXES}
    with pytest.raises(IntegrityError):
        _insert(conn, 3, FIELD_RESEAL)


@pytest.mark.parametrize("action", [COPY_REMOVAL, FIELD_RESEAL])
async def test_the_loser_of_a_race_is_answered_with_the_winning_proposal(monkeypatch, action) -> None:
    winner = SimpleNamespace(id=uuid.uuid4(), status="pending")
    monkeypatch.setattr(kb_cleanup_proposals, "find_pending_proposal", AsyncMock(side_effect=[None, winner]))
    monkeypatch.setattr(kb_cleanup_proposals, "audit_log", AsyncMock(return_value=True))
    service = SimpleNamespace(session=SimpleNamespace(rollback=AsyncMock()))
    lost = AsyncMock(side_effect=IntegrityError("insert", {}, Exception("unique violation")))

    found = await kb_cleanup_proposals.create_proposal_once(
        service, action, "scope", "all", lost, current_user={"user_id": str(uuid.uuid4())}, resource="test"
    )

    assert found is winner
