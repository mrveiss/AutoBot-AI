# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The dev file watcher maps a save to its module, coalesces into one restart, and never runs in production (#22946)."""

import asyncio
import types

import pytest

from services import backend_restart
from utils import hot_reload_manager as hrm


def _settings(monkeypatch, *, hot_reload: bool, debug_mode: bool) -> None:
    feature = types.SimpleNamespace(hot_reload=hot_reload, debug_mode=debug_mode)
    monkeypatch.setattr(hrm, "config", types.SimpleNamespace(feature=feature))


@pytest.mark.parametrize(
    "flags", [(False, False), (True, False), (False, True)], ids=["both-off", "reload-only", "debug-only"]
)
@pytest.mark.asyncio
async def test_production_settings_refuse_to_start_the_watcher(monkeypatch, flags):
    _settings(monkeypatch, hot_reload=flags[0], debug_mode=flags[1])
    manager = hrm.HotReloadManager()
    with pytest.raises(hrm.HotReloadDisabled):
        await manager.start()
    assert manager.observer is None


def test_the_watcher_is_allowed_only_with_both_dev_settings(monkeypatch):
    _settings(monkeypatch, hot_reload=True, debug_mode=True)
    assert hrm.hot_reload_allowed()


def test_a_saved_py_file_maps_to_its_module_under_the_backend_root():
    manager = hrm.HotReloadManager()
    root = hrm._SRC_ROOT
    assert manager._path_to_module_name(root / "async_chat_workflow.py") == "async_chat_workflow"
    assert manager._path_to_module_name(root / "services" / "backend_restart.py") == "services.backend_restart"
    assert manager._path_to_module_name(root / "services" / "__init__.py") == "services"
    assert manager._path_to_module_name(root.parent / "elsewhere" / "x.py") is None


class _FakeSlm:
    def __init__(self):
        self.actions = []

    async def get_role_owners(self):
        return {backend_restart.BACKEND_ROLE: ["node-a"]}

    async def node_service_action(self, node_id, service, action):
        self.actions.append((node_id, service, action))
        return {"success": True}


@pytest.mark.asyncio
async def test_two_saves_of_a_watched_module_schedule_one_coalesced_restart(monkeypatch):
    slm = _FakeSlm()
    monkeypatch.setattr(backend_restart, "get_slm_client", lambda: slm)
    monkeypatch.setattr(backend_restart, "RESPONSE_FLUSH_DELAY_SECONDS", 0)
    monkeypatch.setattr(backend_restart, "_pending", None)
    monkeypatch.setattr(backend_restart, "_lock", asyncio.Lock())
    manager = hrm.HotReloadManager()
    manager.watched_modules["async_chat_workflow"] = object()

    save = hrm._SRC_ROOT / "async_chat_workflow.py"
    await asyncio.gather(manager._handle_file_change(save), manager._handle_file_change(save))
    await backend_restart._pending

    assert len(slm.actions) == 1


class _FakeWatcher:
    def __init__(self, fail: bool = False):
        self.started = 0
        self.registered = 0
        self.fail = fail

    async def start(self):
        self.started += 1
        if self.fail:
            raise RuntimeError("observer failed")

    def register_chat_workflow_modules(self):
        self.registered += 1


@pytest.mark.parametrize(
    "flags", [(False, False), (True, False), (False, True)], ids=["both-off", "reload-only", "debug-only"]
)
@pytest.mark.asyncio
async def test_boot_restore_stays_off_unless_both_settings_are_on(monkeypatch, flags):
    _settings(monkeypatch, hot_reload=flags[0], debug_mode=flags[1])
    fake = _FakeWatcher()
    monkeypatch.setattr(hrm, "hot_reload_manager", fake)
    monkeypatch.setattr(hrm, "_claim_watcher", lambda: True)
    await hrm.restore_hot_reload()
    assert fake.started == 0 and fake.registered == 0


@pytest.mark.asyncio
async def test_boot_restore_starts_the_watcher_when_both_settings_are_on(monkeypatch):
    _settings(monkeypatch, hot_reload=True, debug_mode=True)
    fake = _FakeWatcher()
    monkeypatch.setattr(hrm, "hot_reload_manager", fake)
    monkeypatch.setattr(hrm, "_claim_watcher", lambda: True)
    await hrm.restore_hot_reload()
    assert fake.started == 1 and fake.registered == 1


@pytest.mark.asyncio
async def test_a_failing_watcher_start_is_logged_not_raised(monkeypatch):
    _settings(monkeypatch, hot_reload=True, debug_mode=True)
    monkeypatch.setattr(hrm, "hot_reload_manager", _FakeWatcher(fail=True))
    monkeypatch.setattr(hrm, "_claim_watcher", lambda: True)
    await hrm.restore_hot_reload()  # must not raise into startup


@pytest.mark.asyncio
async def test_a_worker_that_does_not_win_the_lock_starts_no_watcher(monkeypatch):
    _settings(monkeypatch, hot_reload=True, debug_mode=True)
    fake = _FakeWatcher()
    monkeypatch.setattr(hrm, "hot_reload_manager", fake)
    monkeypatch.setattr(hrm, "_claim_watcher", lambda: False)
    await hrm.restore_hot_reload()
    assert fake.started == 0
