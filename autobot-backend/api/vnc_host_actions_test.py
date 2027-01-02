# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Typed text and the input delay of the chat Desktop controls (#22145)."""

import importlib

import pytest

from api import vnc_host_actions as actions
from api.user_ssh_hosts import HostViewer

VIEWER = HostViewer({"user_id": "u-1", "role": "admin"})


class _Recorder:
    def __init__(self):
        self.keys = []

    async def key(self, keysym, down):
        self.keys.append((keysym, down))


@pytest.mark.asyncio
async def test_tab_and_newline_in_typed_text_send_the_named_keysyms():
    session = _Recorder()
    await actions._type(session, "a\tb\n")
    downs = [k for k, down in session.keys if down]
    assert downs == [ord("a"), 0xFF09, ord("b"), 0xFF0D]


@pytest.mark.parametrize("raw", ["inf", "nan", "-1", "0", "999", "junk"])
def test_input_delay_is_always_finite_and_bounded(monkeypatch, raw):
    monkeypatch.setenv("AUTOBOT_VNC_INPUT_STEP_DELAY_S", raw)
    try:
        reloaded = importlib.reload(actions)
        assert 0.0 <= reloaded.VNC_INPUT_STEP_DELAY_S <= 5.0
    finally:
        monkeypatch.delenv("AUTOBOT_VNC_INPUT_STEP_DELAY_S")
        importlib.reload(actions)


@pytest.mark.asyncio
async def test_context_action_reports_the_hosts_screen_size_only():
    class _Session:
        width, height = 1280, 720

    result = await actions._dispatch(_Session(), "context", {})
    assert result["resolution"] == "1280x720"
    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_desktop_context_requires_a_secrets_host_and_never_reads_the_local_display(monkeypatch):
    from fastapi import HTTPException

    from api import vnc_manager

    def refuse(viewer, host_id):
        raise HTTPException(status_code=404, detail="host_not_found")

    monkeypatch.setattr(vnc_manager, "resolve_host_id", refuse)
    with pytest.raises(HTTPException) as exc:
        await vnc_manager._host_desktop_context(VIEWER, "fleet-node-1")
    assert exc.value.status_code == 404

    async def fake_run(viewer, host_id, action, **params):
        return {"status": "success", "message": "Context read", "resolution": "800x600"}

    monkeypatch.setattr(vnc_manager, "resolve_host_id", lambda viewer, h: h)
    monkeypatch.setattr(vnc_manager, "run_on_host", fake_run)
    ctx = await vnc_manager._host_desktop_context(VIEWER, "h1")
    assert ctx["desktop"] == {"resolution": "800x600"}
    assert ctx["system"] == {} and ctx["processes"] == []


@pytest.mark.asyncio
async def test_a_failed_save_leaves_no_session_and_holds_no_lock(monkeypatch):
    from fastapi import HTTPException

    from api import vnc_manager

    async def fail(viewer, host_id):
        assert not vnc_manager._session_lock.locked()
        raise HTTPException(status_code=502, detail="unreachable")

    monkeypatch.setattr(vnc_manager, "_host_desktop_context", fail)
    monkeypatch.setattr(vnc_manager, "_session_states", {})
    save = vnc_manager.save_session_desktop_state.__wrapped__
    with pytest.raises(HTTPException):
        await save(session_id="s1", host_id="h1", admin_check=True, viewer=VIEWER)
    assert vnc_manager._session_states == {}
