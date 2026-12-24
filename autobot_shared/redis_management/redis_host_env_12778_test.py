# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""REDIS_HOST env resolution in RedisConnectionManager._load_redis_config (#12778).

The slm-agent unit sets REDIS_HOST/AUTOBOT_REDIS_HOST, but _load_redis_config
never read either. It asked the backend ConfigManager — unimportable under the
agent's SYSTEM interpreter — and then fell back to NetworkConstants.REDIS_VM_IP,
which resolves to the EMPTY STRING in that context. _validate_config_host
(#11449) then correctly refused to dial a blank host, so the agent silently
dropped every event it collected, including the backend crash-loop transition
that is the one signal that would surface a crashing service in the GUI.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

_SHARED_ROOT = Path(__file__).resolve().parents[2]


def _load_connection_manager():
    """Load connection_manager.py standalone (heavy package __init__ chain)."""
    name = "_cm_12778"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, _SHARED_ROOT / "autobot_shared" / "redis_management" / "connection_manager.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_cm = pytest.importorskip("redis") and _load_connection_manager()
# #19232: the host chain lives in the one endpoint resolver the manager reads.
from autobot_shared.redis_management import endpoint as _endpoint  # noqa: E402


@pytest.fixture
def cold_ssot():
    """The SSOT module with its process-wide config cache empty, before and after."""
    import autobot_shared.ssot_config as ssot_config

    ssot_config.get_config.cache_clear()
    yield ssot_config
    ssot_config.get_config.cache_clear()


class TestRedisHostFromEnv:
    def test_reads_redis_host(self, monkeypatch):
        monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
        monkeypatch.setenv("REDIS_HOST", "127.0.0.1")
        assert _endpoint.redis_host_from_env() == "127.0.0.1"

    def test_reads_autobot_redis_host(self, monkeypatch):
        """The slm-agent unit sets BOTH; either alone must work."""
        monkeypatch.delenv("REDIS_HOST", raising=False)
        monkeypatch.setenv("AUTOBOT_REDIS_HOST", "10.0.0.9")
        assert _endpoint.redis_host_from_env() == "10.0.0.9"

    def test_prefers_redis_host_over_autobot_prefixed(self, monkeypatch):
        monkeypatch.setenv("REDIS_HOST", "first")
        monkeypatch.setenv("AUTOBOT_REDIS_HOST", "second")
        assert _endpoint.redis_host_from_env() == "first"

    def test_blank_and_whitespace_are_not_a_host(self, monkeypatch):
        """An empty env var must not shadow the fallback — a blank host is the
        exact failure mode this issue is about."""
        monkeypatch.setenv("REDIS_HOST", "   ")
        monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
        assert _endpoint.redis_host_from_env() is None

    def test_returns_none_when_unset(self, monkeypatch):
        monkeypatch.delenv("REDIS_HOST", raising=False)
        monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
        assert _endpoint.redis_host_from_env() is None


class TestLoadRedisConfigPrecedence:
    """Order must be: env > NetworkConstants fallback; the config manager is not a tier (#21570)."""

    def _mgr(self):
        return _cm.RedisConnectionManager.__new__(_cm.RedisConnectionManager)

    def test_env_used_when_config_manager_is_unavailable(self, monkeypatch):
        """The agent's actual situation: no importable config layer."""
        monkeypatch.setenv("REDIS_HOST", "127.0.0.1")
        assert self._mgr()._load_redis_config()["host"] == "127.0.0.1"

    def test_env_used_when_constants_resolve_empty(self, monkeypatch):
        """NetworkConstants.REDIS_VM_IP is '' outside the backend interpreter —
        the env var must win rather than yielding a blank host."""
        monkeypatch.setattr(_endpoint.NetworkConstants, "REDIS_VM_IP", "", raising=False)
        monkeypatch.setenv("REDIS_HOST", "127.0.0.1")
        assert self._mgr()._load_redis_config()["host"] == "127.0.0.1"

    def test_env_beats_the_backend_config_manager(self, monkeypatch, cold_ssot):
        """#21570: the manager's Redis section only re-serves SSOT values, unset defaults
        included, so an importable manager must not decide the endpoint over REDIS_*."""

        class _Manager:
            @staticmethod
            def get_redis_config():
                return {"host": "manager-host", "port": 6300, "username": "manager"}

        # Nothing caches a config manager today. If such a cache came back, this keeps one filled by an
        # earlier test from hiding the fake below, which would let this control pass vacuously.
        _cm.RedisConnectionManager.reset_instance()
        backend_config = types.ModuleType("config")
        backend_config.config = backend_config.config_manager = _Manager()
        monkeypatch.setitem(sys.modules, "config", backend_config)
        monkeypatch.setenv("REDIS_HOST", "env-host")
        monkeypatch.setenv("REDIS_PORT", "6399")
        monkeypatch.setenv("REDIS_USERNAME", "env-user")
        monkeypatch.setenv("AUTOBOT_REDIS_TLS_ENABLED", "false")
        endpoint = _endpoint.resolve_redis_endpoint()
        assert (endpoint.host, endpoint.port, endpoint.username) == ("env-host", 6399, "env-user")

    def test_env_beats_unset_ssot_defaults_from_a_cold_cache(self, monkeypatch, cold_ssot):
        """The first resolution in a process: no SSOT config built yet, only REDIS_* set."""
        for name in ("AUTOBOT_REDIS_HOST", "AUTOBOT_REDIS_PORT"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("REDIS_HOST", "env-host")
        monkeypatch.setenv("REDIS_PORT", "6399")
        monkeypatch.setenv("AUTOBOT_REDIS_TLS_ENABLED", "false")
        assert cold_ssot.get_config.cache_info().currsize == 0
        endpoint = _endpoint.resolve_redis_endpoint()
        assert (endpoint.host, endpoint.port) == ("env-host", 6399)
        assert _endpoint.ssot_redis_host() != "env-host", "the SSOT default differs, so the env tier answered"

    def test_falls_back_to_constants_when_nothing_else_set(self, monkeypatch):
        monkeypatch.setattr(_endpoint.NetworkConstants, "REDIS_VM_IP", "10.0.0.4", raising=False)
        monkeypatch.delenv("REDIS_HOST", raising=False)
        monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
        assert self._mgr()._load_redis_config()["host"] == "10.0.0.4"
