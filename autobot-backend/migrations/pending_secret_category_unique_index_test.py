# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision 20261225_139 builds both indexes over existing duplicates without touching a row (#23552, #17038)."""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from migrations.pending_unique import timestamp_literal
from testkit.pending_index_upgrade import (
    approvals_table,
    insert_pending,
    load_revision,
    row_created_at,
    run_upgrade,
    stored_rows,
)

_NAME = "20261225_139_approvals_pending_secret_duplicate_and_category_unique.py"
_SECRET = "uq_approvals_pending_secret_duplicate_cleanup"  # pragma: allowlist secret
_CATEGORY = "uq_approvals_pending_category_stale_ids"


@pytest.fixture
def conn():
    with approvals_table() as connection:
        connection.connection.driver_connection.create_function(
            "jsonb_hash_extended",
            2,
            lambda value, _seed: int.from_bytes(hashlib.sha256(str(value).encode()).digest()[:7], "big"),
            deterministic=True,
        )
        yield connection


def test_the_revision_chains_after_the_previous_head_and_is_a_baseline_marker() -> None:
    from migrations.baseline import INDEX_MARKERS

    mod = load_revision(_NAME)
    assert (mod.revision, mod.down_revision) == ("20261225_139", "20261222_138")
    assert INDEX_MARKERS["20261225_139"] == (("approvals", _SECRET), ("approvals", _CATEGORY))


def test_existing_duplicates_do_not_fail_the_upgrade_and_no_row_changes(conn, monkeypatch) -> None:
    for row_id in (1, 2, 3):
        insert_pending(conn, row_id, "secret_duplicate_cleanup", group_digest="dup")
    for row_id in (4, 5):
        insert_pending(conn, row_id, "category_stale_ids_drop", category_id="c", fact_ids='["f"]')
    before = stored_rows(conn)

    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)

    assert stored_rows(conn) == before
    assert predicates[_SECRET].endswith(f"AND created_at > TIMESTAMP '{row_created_at(3)}'")
    insert_pending(conn, 6, "secret_duplicate_cleanup", group_digest="dup")  # the old rows are outside the index
    with pytest.raises(IntegrityError):
        insert_pending(conn, 7, "secret_duplicate_cleanup", group_digest="dup")  # two new ones are still stopped


@pytest.mark.parametrize("copies", [3, 400])
def test_the_predicate_does_not_grow_with_the_duplicates(conn, monkeypatch, copies) -> None:
    for row_id in range(1, copies + 1):
        insert_pending(conn, row_id, "secret_duplicate_cleanup", group_digest="dup")

    predicate = run_upgrade(load_revision(_NAME), conn, monkeypatch)[_SECRET]

    expected = (
        "status = 'pending' AND context ->> 'action' = 'secret_duplicate_cleanup' "
        f"AND created_at > TIMESTAMP '{row_created_at(copies)}'"
    )
    assert predicate == expected and len(predicate) < 200


@pytest.mark.parametrize(
    "value, literal",
    [
        (datetime(2026, 1, 2, 3, 4, 5, 6), "TIMESTAMP '2026-01-02 03:04:05.000006'"),
        (
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2))),
            "TIMESTAMPTZ '2026-01-02 01:04:05.000000+00:00'",
        ),
    ],
)
def test_the_cutoff_is_a_constant_of_the_columns_type(value, literal) -> None:
    assert timestamp_literal(value) == literal


def test_one_pending_proposal_per_key_and_other_batches_stay_free(conn, monkeypatch) -> None:
    predicates = run_upgrade(load_revision(_NAME), conn, monkeypatch)
    assert "created_at" not in predicates[_SECRET] + predicates[_CATEGORY]
    insert_pending(conn, 1, "category_stale_ids_drop", category_id="c", fact_ids='["a"]')
    insert_pending(conn, 2, "category_stale_ids_drop", category_id="c", fact_ids='["b"]')
    insert_pending(conn, 3, "secret_duplicate_cleanup", group_digest="g")
    insert_pending(conn, 4, "secret_duplicate_cleanup", group_digest="h")

    with pytest.raises(IntegrityError):
        insert_pending(conn, 5, "category_stale_ids_drop", category_id="c", fact_ids='["a"]')
