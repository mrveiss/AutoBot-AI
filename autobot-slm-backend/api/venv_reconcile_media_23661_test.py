# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The optional media libraries are installed on their own step and never fail a component sync (#23661)."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from api import venv_reconcile


async def _install(tmp_path, monkeypatch, results: list[bool]):
    await asyncio.to_thread((tmp_path / "requirements.txt").write_text, "fastapi\n", encoding="utf-8")
    await asyncio.to_thread((tmp_path / "requirements-media.txt").write_text, "scipy\n", encoding="utf-8")
    paths = {"autobot-backend": (str(tmp_path / "requirements.txt"), "pip")}
    monkeypatch.setattr("api.code_sync._COMPONENT_PIP_PATHS", paths)
    run = AsyncMock(side_effect=results)
    monkeypatch.setattr(venv_reconcile, "_run_pip_install", run)
    steps: list[str] = []
    installed = await venv_reconcile.install_pip_deps_for_component("autobot-backend", steps)
    manifests = [call.args[1].rsplit("/", 1)[1] for call in run.await_args_list]
    if len(manifests) == 2:  # the optional budget, not the required step's
        from services.post_sync_timeouts import OPTIONAL_POST_SYNC_TIMEOUT_S

        assert run.await_args_list[1].kwargs == {"timeout": OPTIONAL_POST_SYNC_TIMEOUT_S}
    return installed, manifests, [s for s in steps if s.startswith("WARNING: optional media")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("media_ok", "warnings"), [(True, 0), (False, 1)])
async def test_the_sync_succeeds_whatever_the_media_install_does(tmp_path, monkeypatch, media_ok, warnings):
    installed, manifests, warned = await _install(tmp_path, monkeypatch, [True, media_ok])
    assert installed is True
    assert manifests == ["requirements.txt", "requirements-media.txt"]
    assert len(warned) == warnings


@pytest.mark.asyncio
async def test_a_failed_required_install_fails_the_sync_and_skips_the_media_step(tmp_path, monkeypatch):
    installed, manifests, _ = await _install(tmp_path, monkeypatch, [False])
    assert installed is False and manifests == ["requirements.txt"]
