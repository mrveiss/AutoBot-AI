# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When a verification puts the database guard into effect, and that the guard never fails one (#22004).

The guard itself is tested against PostgreSQL in ``tests/migrations/test_audit_log_guard.py``.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.audit import chain_watch, db_guard, integrity
from services.audit.integrity import IntegrityReport

_NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


def _report(**values) -> IntegrityReport:
    return IntegrityReport(**{"ok": True, "checked_at": _NOW, "head_seq": 3, "head_hash": "a" * 64, **values})


@pytest.fixture
def guard(monkeypatch) -> tuple[AsyncMock, AsyncMock]:
    """``ensure_on`` and ``check``, recorded instead of run."""
    switch_on, check = AsyncMock(return_value=False), AsyncMock()
    monkeypatch.setattr(db_guard, "ensure_on", switch_on)
    monkeypatch.setattr(db_guard, "check", check)
    return switch_on, check


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("from_seq", "covers_chain", "ok", "counted", "expected"),
    [
        (None, True, True, True, (1, 0)),  # a full run that counts as a success
        (None, True, True, False, (0, 1)),  # full and clean, but it made the mark or was not stored
        (None, True, False, False, (0, 1)),  # full, with a finding
        (2, True, True, True, (0, 0)),  # new rows only
        (2, False, True, False, (0, 0)),  # part of the chain, on demand
    ],
)
async def test_only_a_full_run_that_counts_as_a_success_switches_the_guard_on(
    monkeypatch, guard, from_seq, covers_chain, ok, counted, expected
) -> None:
    report = _report(ok=ok)
    monkeypatch.setattr(integrity, "verify_chain", AsyncMock(return_value=report))
    monkeypatch.setattr(chain_watch, "_last_report", None)
    for step in ("_settle_mark", "_publish_live", "_record_failed"):
        monkeypatch.setattr(chain_watch, step, AsyncMock())
    monkeypatch.setattr(chain_watch, "_record_ok", AsyncMock(return_value=counted))
    assert await chain_watch._run(from_seq, report.published, covers_chain=covers_chain) is report
    switch_on, check = guard
    assert (switch_on.await_count, check.await_count) == expected
    if expected[0]:
        switch_on.assert_awaited_once_with(report)


@pytest.mark.asyncio
async def test_the_chain_is_verified_once_more_when_the_guard_has_just_gone_on(monkeypatch, guard) -> None:
    """A row changed between the clean verification and the guard is found at once, not at the next daily run."""
    before, after = _report(), _report(ok=False)
    guard[0].return_value = True
    monkeypatch.setattr(integrity, "verify_chain", AsyncMock(side_effect=[before, after]))
    monkeypatch.setattr(integrity, "published_with_breaks", AsyncMock(return_value=after.published))
    monkeypatch.setattr(chain_watch, "_last_report", None)
    for step in ("_settle_mark", "_publish_live", "_record_failed"):
        monkeypatch.setattr(chain_watch, step, AsyncMock())
    monkeypatch.setattr(chain_watch, "_record_ok", AsyncMock(return_value=True))
    assert await chain_watch._run(None, before.published, covers_chain=True) is after
    assert integrity.verify_chain.await_args_list[1].args == (None, after.published), "the whole chain"
    chain_watch._record_failed.assert_awaited_once_with(after, covers_chain=True)
    guard[1].assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tail_check", "stored", "counted"),
    [
        (integrity.TAIL_MATCHED, True, True),
        (integrity.TAIL_MATCHED, False, False),
        (integrity.TAIL_REBUILT, True, False),
        (integrity.TAIL_UNAVAILABLE, True, False),
    ],
)
async def test_a_clean_run_counts_only_with_its_tail_compared_and_its_result_stored(
    monkeypatch, tail_check, stored, counted
) -> None:
    monkeypatch.setattr(chain_watch, "_store_verified", AsyncMock(return_value=stored))
    assert await chain_watch._record_ok(_report(tail_check=tail_check), full=True) is counted


@pytest.mark.asyncio
async def test_a_guard_that_cannot_be_switched_on_does_not_fail_the_verification(monkeypatch) -> None:
    def _no_database():
        raise OSError("down")

    logged = MagicMock()
    monkeypatch.setattr(db_guard, "db_session_context", _no_database)
    monkeypatch.setattr(db_guard, "logger", logged)
    assert await db_guard.ensure_on(_report()) is False
    await db_guard.check()
    assert [call.args[-1] for call in logged.error.call_args_list] == ["OSError"] * 2, "both tried, and said so"


@pytest.mark.asyncio
async def test_a_clean_run_over_an_empty_chain_still_looks_for_lifted_triggers(monkeypatch) -> None:
    monkeypatch.setattr(db_guard, "check", AsyncMock())
    monkeypatch.setattr(db_guard, "_switch_on", AsyncMock())
    await db_guard.ensure_on(_report(head_seq=0, head_hash=None))
    db_guard.check.assert_awaited_once_with()
    db_guard._switch_on.assert_not_awaited()
