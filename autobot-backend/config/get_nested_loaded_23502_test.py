# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``get_nested_loaded`` reads the configuration already in memory and never reloads (#23502).

The egress check calls it on every outbound request; a stale-cache reload there would block the event loop.
"""

from config import _ConfigStub
from config.sync_ops import SyncOperationsMixin


class _Config(SyncOperationsMixin):
    CACHE_DURATION = 60

    def __init__(self):
        self._sync_lock = None
        self._config = {"backend": {"llm": {"ollama": {"endpoint": "http://10.0.0.7:11434"}}}}
        self._sync_cache_timestamp = None  # stale: get_nested would reload now
        self._sync_reloading = False
        self.reloads = 0

    def _reload_config(self):
        self.reloads += 1


def test_a_stale_cache_is_read_as_loaded_without_a_reload():
    cfg = _Config()
    assert cfg.get_nested_loaded("backend.llm.ollama.endpoint") == "http://10.0.0.7:11434"
    assert cfg.reloads == 0


def test_a_missing_path_returns_the_default():
    assert _Config().get_nested_loaded("backend.llm.vllm.endpoint", "d") == "d"


def test_the_control_get_nested_does_reload_on_a_stale_cache():
    cfg = _Config()
    cfg.get_nested("backend")
    assert cfg.reloads == 1


def test_the_reentry_stub_has_the_same_accessor(monkeypatch):
    monkeypatch.setattr("config.manager_stub._real_manager", lambda: None)  # else it forwards (#23781)
    assert _ConfigStub().get_nested_loaded("backend.llm.ollama", {}) == {}
