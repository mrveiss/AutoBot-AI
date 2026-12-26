# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A one-shot script does not start the background adoption its exit would cancel (#18122)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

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
