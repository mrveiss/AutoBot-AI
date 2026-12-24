# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The optional media libraries are installed on their own step and never fail a component sync (#23661)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from api import venv_reconcile


@pytest.mark.asyncio
async def test_a_failing_media_install_is_reported_and_does_not_fail_the_sync(tmp_path):
    await asyncio.to_thread((tmp_path / "requirements-media.txt").write_text, "scipy\n", encoding="utf-8")
    run = AsyncMock(side_effect=[True, False])
    steps: list[str] = []
    with patch.object(venv_reconcile, "_run_pip_install", run):
        await venv_reconcile._install_optional_media(
            "autobot-backend", str(tmp_path / "requirements.txt"), "pip", steps
        )
        assert run.await_count == 1
        await venv_reconcile._install_optional_media(
            "autobot-backend", str(tmp_path / "requirements.txt"), "pip", steps
        )
    assert run.await_args.args[1].endswith("requirements-media.txt")
    assert [s for s in steps if s.startswith("WARNING: optional media")]
