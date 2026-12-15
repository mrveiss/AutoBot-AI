# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A full workspace pool is logged once per refusal run by the heartbeat, not as a traceback on every beat (#23105)."""

import logging
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from services.agent_terminal import session_workspace as sw

KEY = (uuid.uuid4(), "chat:a")


@pytest.fixture(autouse=True)
def _clean_state():
    sw._renewal_refused.clear()
    yield
    sw._renewal_refused.clear()


async def _beat_once(monkeypatch, outcome):
    monkeypatch.setattr(sw, "_take_lease", AsyncMock(side_effect=outcome))
    monkeypatch.setitem(sw._holders, KEY, {"agent:s-1"})
    await sw._renew_holder(KEY, Path("/unused"), "agent:s-1")


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno == logging.WARNING and "not renewed" in r.getMessage()]


@pytest.mark.asyncio
async def test_two_beats_at_the_cap_warn_once_and_never_log_a_traceback(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    for _ in range(2):
        await _beat_once(monkeypatch, sw.WorkspaceUnavailable("full"))

    assert len(_warnings(caplog)) == 1
    assert not [r for r in caplog.records if r.exc_info]


@pytest.mark.asyncio
async def test_a_success_then_the_cap_again_warns_again(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    await _beat_once(monkeypatch, sw.WorkspaceUnavailable("full"))
    await _beat_once(monkeypatch, [None])
    await _beat_once(monkeypatch, sw.WorkspaceUnavailable("full"))

    assert len(_warnings(caplog)) == 2


@pytest.mark.asyncio
async def test_a_released_then_retaken_key_warns_again_on_its_first_refusal(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(sw, "_release_in_db", AsyncMock())
    await _beat_once(monkeypatch, sw.WorkspaceUnavailable("full"))
    await sw._release_hold(KEY, "agent:s-1")
    await _beat_once(monkeypatch, sw.WorkspaceUnavailable("full"))

    assert len(_warnings(caplog)) == 2


@pytest.mark.asyncio
async def test_a_successful_take_clears_the_warned_mark(monkeypatch, tmp_path):
    """`_leased_directory` re-arms the warning itself, not only a renewal or a release does."""
    monkeypatch.setattr(sw, "_holders", {})
    monkeypatch.setattr(sw, "_heartbeats", {})
    monkeypatch.setattr(sw, "_workspaces_root", lambda: tmp_path)
    monkeypatch.setattr(sw, "_prepared_directory", AsyncMock(return_value=str(tmp_path)))
    monkeypatch.setattr(sw, "_beat", AsyncMock())
    sw._renewal_refused.add(KEY)

    await sw._leased_directory(KEY[0], KEY[1], "agent:s-1")

    assert KEY not in sw._renewal_refused
    await sw._heartbeats[KEY]
