# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The background work a new knowledge base starts: who starts it (#18122) and what one failure stops (#15742)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import knowledge_factory as kf


@pytest.mark.parametrize("skipped", [False, True], ids=["server", "script"])
def test_adoption_starts_unless_the_process_skipped_it(monkeypatch, skipped: bool) -> None:
    monkeypatch.setattr(kf, "_adopt_in_this_process", True)
    if skipped:
        kf.skip_legacy_adoption_in_this_process()
    with patch.object(kf, "fire_and_forget") as started, patch.object(kf, "_adopt_then_backfill"):
        kf._adopt_legacy_facts(MagicMock())
    assert started.called is not skipped


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", range(5))
async def test_one_failed_start_step_does_not_cancel_the_others(monkeypatch, failing: int) -> None:
    """#15742: a timed-out adoption also cost that start the backfill, the index rebuild and the proposals."""
    steps = [AsyncMock() for _ in range(5)]
    steps[failing].side_effect = TimeoutError()
    kb = MagicMock(adopt_legacy_facts=steps[0], backfill_document_visibility=steps[1])
    monkeypatch.setattr(kf, "rebuild_category_quarantine_index", steps[2])
    monkeypatch.setattr(kf, "propose_stale_category_ids_logged", steps[3])
    monkeypatch.setattr(kf, "propose_key_removal", steps[4])
    with patch.object(kf, "logger") as log:
        await kf._adopt_then_backfill(kb)
    assert [step.await_count for step in steps] == [1] * 5
    log.exception.assert_called_once()
