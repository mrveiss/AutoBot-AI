# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``BUDGET_EXHAUSTED_SQL`` agrees with the enforcement helpers at every boundary, in both modes (#22824)."""

import sqlite3

import pytest

from llc.models.budget import BUDGET_EXHAUSTED_SQL, token_limit_blocks

_LIMIT = 1000


def _sql_exhausted(**row) -> bool:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE b (budget_mode TEXT, budget_limit REAL, budget_spent REAL, token_limit INT, tokens_spent INT)"
    )
    db.execute("INSERT INTO b VALUES (:budget_mode, :budget_limit, :budget_spent, :token_limit, :tokens_spent)", row)
    return bool(db.execute(f"SELECT {BUDGET_EXHAUSTED_SQL} FROM b").fetchone()[0])  # nosec B608 -- module constant


@pytest.mark.parametrize("spent", [0, _LIMIT - 1, _LIMIT, _LIMIT + 1])
@pytest.mark.parametrize("limit", [-5, 0, _LIMIT])
def test_tokens_mode_matches_token_limit_blocks(spent, limit):
    row = dict(budget_mode="tokens", budget_limit=10, budget_spent=0, token_limit=limit, tokens_spent=spent)
    assert _sql_exhausted(**row) is token_limit_blocks(spent, limit)


@pytest.mark.parametrize("spent", [9, 10, 11])
def test_dollars_mode_blocks_only_over_limit(spent):
    row = dict(budget_mode="dollars", budget_limit=10, budget_spent=spent, token_limit=None, tokens_spent=0)
    assert _sql_exhausted(**row) is (spent > 10)


@pytest.mark.parametrize(("spent", "expected"), [(10, False), (11, True)])
def test_tokens_mode_without_token_limit_falls_back_to_dollars(spent, expected):
    row = dict(budget_mode="tokens", budget_limit=10, budget_spent=spent, token_limit=None, tokens_spent=10**9)
    assert _sql_exhausted(**row) is expected
