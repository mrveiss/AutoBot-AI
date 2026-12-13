#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for ConfigRegistry."""

import os
import time
from unittest.mock import MagicMock, patch

import pytest

from autobot_shared.ssot_config import DEFAULT_LLM_MODEL


@pytest.fixture(autouse=True)
def _drop_the_config_a_cleared_env_cached():
    """Tests here run ConfigRegistry inside ``patch.dict(os.environ, clear=True)``, whose first import of
    ``registry_defaults`` caches an SSOT config built from that empty environment; it would leave every
    later test with no AUTOBOT_FRONTEND_SERVED_BY and a production ``config.frontend_url`` (#19326). Looked up
    on the module, not imported by name: ssot_config_test reloads the module, replacing ``get_config``."""
    yield
    import autobot_shared.ssot_config as ssot

    ssot.get_config.cache_clear()


class TestConfigRegistryBasic:
    """Basic ConfigRegistry functionality tests."""

    def test_get_returns_default_when_no_value(self):
        """Test that get() returns default when key not found anywhere."""
        from config.registry import ConfigRegistry

        # Clear any cached state
        ConfigRegistry.clear_cache()

        # Mock Redis to return None
        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                result = ConfigRegistry.get("nonexistent.key", default="fallback")
                assert result == "fallback"

    def test_get_returns_redis_value_when_available(self):
        """Test that get() returns Redis value when available."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Mock Redis to return a value
        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value="redis_value"):
            result = ConfigRegistry.get("some.key", default="default")
            assert result == "redis_value"

    def test_get_returns_env_value_when_redis_unavailable(self):
        """Test that get() falls back to env when Redis unavailable."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Mock Redis to return None (not found)
        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            # Set environment variable (AUTOBOT_REDIS_HOST format)
            with patch.dict(os.environ, {"AUTOBOT_REDIS_HOST": "env_host"}):
                result = ConfigRegistry.get("redis.host", default="default_host")
                assert result == "env_host"

    def test_get_uses_cache_on_subsequent_calls(self):
        """Test that get() uses cache on repeated calls."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # First call - fetch from Redis
        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value="cached_value") as mock_redis:
            result1 = ConfigRegistry.get("cache.test.key")
            assert result1 == "cached_value"
            assert mock_redis.call_count == 1

            # Second call - should use cache, not call Redis again
            result2 = ConfigRegistry.get("cache.test.key")
            assert result2 == "cached_value"
            # Redis should NOT be called again
            assert mock_redis.call_count == 1

    def test_clear_cache_resets_state(self):
        """Test that clear_cache() properly resets all cached state."""
        from config.registry import ConfigRegistry

        # Populate cache
        ConfigRegistry._cache["test.key"] = "test_value"
        ConfigRegistry._cache_timestamps["test.key"] = time.time()

        # Clear cache
        ConfigRegistry.clear_cache()

        # Verify cache is empty
        assert len(ConfigRegistry._cache) == 0
        assert len(ConfigRegistry._cache_timestamps) == 0
        assert ConfigRegistry._redis_client is None

    def test_get_handles_none_default(self):
        """Test that get() properly handles None as default."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                result = ConfigRegistry.get("missing.key")
                assert result is None

    def test_get_returns_default_on_exception(self):
        """Test that get() returns default when an exception occurs."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Mock Redis to raise an exception
        with patch.object(ConfigRegistry, "_fetch_from_redis", side_effect=Exception("Test error")):
            with patch.dict(os.environ, {}, clear=True):
                result = ConfigRegistry.get("error.key", default="safe_default")
                assert result == "safe_default"

    def test_get_falls_back_to_env_var(self):
        """Test that get() falls back to environment variable."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {"AUTOBOT_REDIS_HOST": "10.0.0.99"}, clear=True):
                result = ConfigRegistry.get("redis.host", default="10.0.0.4")
                assert result == "10.0.0.99"

    def test_env_var_key_conversion(self):
        """Test that dot notation converts to underscore for env vars."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # "api.port" converts to AUTOBOT_API_PORT — the previous AUTOBOT_BACKEND_API_PORT
        # never matched, so this asserted the caller default rather than the conversion.
        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {"AUTOBOT_API_PORT": "9000"}, clear=True):
                result = ConfigRegistry.get("api.port", default="8001")
                assert result == "9000"


class TestConfigRegistryCaching:
    """ConfigRegistry caching behavior tests."""

    def test_cached_value_returned_without_redis_call(self):
        """Test that cached values don't trigger Redis fetch."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        mock_fetch = MagicMock(return_value="cached_value")
        with patch.object(ConfigRegistry, "_fetch_from_redis", mock_fetch):
            # First call should fetch from Redis
            result1 = ConfigRegistry.get("test.key")
            assert result1 == "cached_value"
            assert mock_fetch.call_count == 1

            # Second call should use cache
            result2 = ConfigRegistry.get("test.key")
            assert result2 == "cached_value"
            assert mock_fetch.call_count == 1  # Still 1, not 2

    def test_cache_expires_after_ttl(self):
        """Test that cache expires after TTL seconds."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()
        original_ttl = ConfigRegistry._ttl_seconds
        ConfigRegistry._ttl_seconds = 0.1  # 100ms for testing

        try:
            mock_fetch = MagicMock(return_value="value")
            with patch.object(ConfigRegistry, "_fetch_from_redis", mock_fetch):
                ConfigRegistry.get("expiring.key")
                assert mock_fetch.call_count == 1

                # Wait for expiration
                time.sleep(0.15)

                ConfigRegistry.get("expiring.key")
                assert mock_fetch.call_count == 2  # Cache expired, fetched again
        finally:
            ConfigRegistry._ttl_seconds = original_ttl

    def test_clear_cache_removes_all_values(self):
        """Test that clear_cache removes all cached values."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value="val"):
            ConfigRegistry.get("key1")
            ConfigRegistry.get("key2")

        assert "key1" in ConfigRegistry._cache
        assert "key2" in ConfigRegistry._cache

        ConfigRegistry.clear_cache()

        assert "key1" not in ConfigRegistry._cache
        assert "key2" not in ConfigRegistry._cache


class TestConfigRegistrySections:
    """ConfigRegistry section operations tests."""

    def test_get_section_returns_dict(self):
        """Test that get_section returns a dictionary of matching keys."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Pre-populate cache with section values
        ConfigRegistry._cache = {
            "redis.host": "10.0.0.4",
            "redis.port": "6379",
            "redis.database": "0",
            "backend.port": "8001",
        }
        ConfigRegistry._cache_timestamps = {k: time.time() for k in ConfigRegistry._cache}

        result = ConfigRegistry.get_section("redis")
        assert result == {
            "host": "10.0.0.4",
            "port": "6379",
            "database": "0",
        }

    def test_get_section_returns_empty_for_no_matches(self):
        """Test that get_section returns empty dict when no keys match."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        ConfigRegistry._cache = {
            "redis.host": "10.0.0.4",
        }
        ConfigRegistry._cache_timestamps = {k: time.time() for k in ConfigRegistry._cache}

        result = ConfigRegistry.get_section("nonexistent")
        assert result == {}

    def test_set_updates_cache(self):
        """Test that set() updates the local cache."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Mock Redis to avoid actual connection
        with patch.object(ConfigRegistry, "_get_redis", return_value=None):
            result = ConfigRegistry.set("test.key", "test_value")

        assert result is True
        assert ConfigRegistry._cache["test.key"] == "test_value"
        assert "test.key" in ConfigRegistry._cache_timestamps

    def test_set_stores_in_redis(self):
        """Test that set() stores value in Redis."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        mock_redis = MagicMock()
        with patch.object(ConfigRegistry, "_get_redis", return_value=mock_redis):
            result = ConfigRegistry.set("redis.host", "10.0.0.1")

        assert result is True
        mock_redis.set.assert_called_once_with("autobot:config:redis.host", "10.0.0.1")

    def test_set_returns_false_on_redis_error(self):
        """Test that set() returns False but still caches on Redis error."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        mock_redis = MagicMock()
        mock_redis.set.side_effect = Exception("Connection failed")
        with patch.object(ConfigRegistry, "_get_redis", return_value=mock_redis):
            result = ConfigRegistry.set("fail.key", "value")

        assert result is False
        # Value should still be cached locally
        assert ConfigRegistry._cache["fail.key"] == "value"

    def test_refresh_bypasses_cache(self):
        """Test that refresh() bypasses cache and fetches fresh from Redis."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Pre-populate cache with old value
        ConfigRegistry._cache["refresh.key"] = "old_value"
        ConfigRegistry._cache_timestamps["refresh.key"] = time.time()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value="new_value") as mock_fetch:
            result = ConfigRegistry.refresh("refresh.key")

        assert result == "new_value"
        mock_fetch.assert_called_once()

    def test_refresh_clears_cache_entry(self):
        """Test that refresh() clears the cache entry before fetching."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        ConfigRegistry._cache["clear.key"] = "cached"
        ConfigRegistry._cache_timestamps["clear.key"] = time.time()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                ConfigRegistry.refresh("clear.key")

        # After refresh with no Redis value and no env, key should not be in cache
        # (since we don't cache defaults)
        assert "clear.key" not in ConfigRegistry._cache


class TestConfigRegistryDefaults:
    """ConfigRegistry defaults integration tests."""

    def test_get_uses_registry_defaults(self):
        """Test that get() uses registry defaults when no value found."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Assert the contract (registry defaults are sourced from SSOT), not a
        # deployment-specific IP literal that only matches one environment.
        from autobot_shared.ssot_config import config as ssot

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                # Should get default from registry_defaults
                result = ConfigRegistry.get("redis.host")
                assert result == ssot.vm.redis

    def test_get_uses_registry_defaults_for_port(self):
        """Test that get() uses registry defaults for port values."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # #22975: registry_defaults snapshots the SSOT at import, and a self-hosted runner exports an ephemeral
        # AUTOBOT_REDIS_PORT first. The default under test is the one a clean environment yields, so rebuild the
        # snapshot under one and rebuild it again from the real environment afterwards.
        import importlib

        import autobot_shared.ssot_config as ssot
        from config import registry_defaults

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            try:
                with patch.dict(os.environ, {}, clear=True):
                    ssot.get_config.cache_clear()
                    importlib.reload(registry_defaults)
                    result = ConfigRegistry.get("redis.port")
                    assert result == "6379"
            finally:
                ssot.get_config.cache_clear()
                importlib.reload(registry_defaults)

    def test_registry_default_overridden_by_redis(self):
        """Test that Redis value takes precedence over registry default."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value="10.0.0.99"):
            result = ConfigRegistry.get("redis.host")
            assert result == "10.0.0.99"

    def test_registry_default_overridden_by_env(self):
        """Test that environment variable takes precedence over registry default."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {"AUTOBOT_REDIS_HOST": "env.host.com"}):
                result = ConfigRegistry.get("redis.host")
                assert result == "env.host.com"

    def test_caller_default_used_when_no_registry_default(self):
        """Test that caller's default is used when key not in registry defaults."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                # Key not in registry_defaults, should use caller's default
                result = ConfigRegistry.get("custom.unknown.key", "caller_default")
                assert result == "caller_default"

    def test_vm_ip_defaults_available(self):
        """Test that VM IP defaults are available."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        # Assert every vm.* default resolves from SSOT rather than pinning
        # deployment-specific IP literals, which only match one environment.
        from autobot_shared.ssot_config import config as ssot

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                assert ConfigRegistry.get("vm.main") == ssot.vm.main
                assert ConfigRegistry.get("vm.frontend") == ssot.vm.frontend
                assert ConfigRegistry.get("vm.npu") == ssot.vm.npu
                assert ConfigRegistry.get("vm.redis") == ssot.vm.redis
                assert ConfigRegistry.get("vm.aistack") == ssot.vm.aistack
                assert ConfigRegistry.get("vm.browser") == ssot.vm.browser

    def test_llm_defaults_available(self):
        """Test that LLM defaults are available."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                assert ConfigRegistry.get("llm.default_model") == DEFAULT_LLM_MODEL
                assert ConfigRegistry.get("llm.embedding_model") == "nomic-embed-text:latest"

    def test_timeout_defaults_available(self):
        """Test that timeout defaults are available."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.object(ConfigRegistry, "_fetch_from_redis", return_value=None):
            with patch.dict(os.environ, {}, clear=True):
                assert ConfigRegistry.get("timeout.http") == "30"
                assert ConfigRegistry.get("timeout.redis") == "5"
                assert ConfigRegistry.get("timeout.llm") == "120"


class TestRedisConnectBackoff:
    """_get_redis() failed-connect backoff (Issue #12674).

    Before #12674 a failed connect was never remembered, so every config lookup
    re-dialled Redis. Importing a module that resolves ~29 config keys with
    Redis unreachable therefore opened 29 blocking connections and tripped the
    'main' circuit breaker purely as an import side effect.
    """

    def test_failed_connect_is_not_retried_within_backoff_window(self):
        """A failed connect suppresses further dial attempts for the interval."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch("autobot_shared.redis_client.get_redis_client", return_value=None) as dial:
            for _ in range(10):
                assert ConfigRegistry._get_redis() is None
            assert dial.call_count == 1

    def test_backoff_expiry_allows_a_fresh_connect_attempt(self):
        """Once the backoff window lapses, Redis is probed again."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch("autobot_shared.redis_client.get_redis_client", return_value=None) as dial:
            assert ConfigRegistry._get_redis() is None
            assert dial.call_count == 1

            ConfigRegistry._redis_retry_after = 0.0  # simulate window expiry
            assert ConfigRegistry._get_redis() is None
            assert dial.call_count == 2

    def test_circular_import_does_not_arm_backoff(self):
        """ImportError is transient (network_constants ↔ redis_client), not an outage.

        Arming the backoff here would wrongly degrade config to
        env/registry_defaults for the whole window on a healthy system.
        """
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch.dict("sys.modules", {"autobot_shared.redis_client": None}):
            assert ConfigRegistry._get_redis() is None
        assert ConfigRegistry._redis_retry_after == 0.0

    def test_successful_connect_is_cached_and_reused(self):
        """A healthy Redis is dialled once and reused, backoff never armed."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()
        client = MagicMock()

        with patch("autobot_shared.redis_client.get_redis_client", return_value=client) as dial:
            for _ in range(5):
                assert ConfigRegistry._get_redis() is client
            assert dial.call_count == 1
        assert ConfigRegistry._redis_retry_after == 0.0

    def test_clear_cache_resets_backoff(self):
        """clear_cache() re-enables immediate probing."""
        from config.registry import ConfigRegistry

        ConfigRegistry.clear_cache()

        with patch("autobot_shared.redis_client.get_redis_client", return_value=None):
            ConfigRegistry._get_redis()
        assert ConfigRegistry._redis_retry_after > 0.0

        ConfigRegistry.clear_cache()
        assert ConfigRegistry._redis_retry_after == 0.0
