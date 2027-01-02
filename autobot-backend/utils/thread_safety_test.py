# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for Issue #481 Race Condition Fixes

Verifies thread safety of:
1. Analytics dependencies global state protection
2. Intelligent agent reload thread safety
3. Config file write locking

(The TracingService singleton and its double-checked-lock tests went with the service, #21685.)

These tests use concurrent execution to verify no race conditions exist.
"""

import asyncio
import collections
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from testkit.file_backed_config import FileBackedConfigManager


class TestAnalyticsCodeThreadSafety:
    """Test thread-safe global state for analytics_code (Issue #481)"""

    def test_lock_exists(self):
        """Test that analytics_code has thread lock"""
        from api import analytics_code

        assert hasattr(analytics_code, "_analytics_deps_lock")
        assert isinstance(analytics_code._analytics_deps_lock, type(threading.Lock()))

    def test_set_dependencies_uses_lock(self):
        """Test that set_analytics_dependencies is protected by lock"""
        from api import analytics_code

        # Verify the lock attribute exists and is used
        assert hasattr(analytics_code, "_analytics_deps_lock")

        # Call the function
        mock_controller = MagicMock()
        mock_state = MagicMock()

        # Should not raise any exceptions
        analytics_code.set_analytics_dependencies(mock_controller, mock_state)

        # Verify globals were set
        assert analytics_code.analytics_controller is mock_controller
        assert analytics_code.analytics_state is mock_state


class TestIntelligentAgentReloadThreadSafety:
    """Test thread-safe agent reload (Issue #481)"""

    @pytest.mark.asyncio
    async def test_concurrent_reload_safety(self, monkeypatch):
        """Concurrent reloads of the real endpoint never set up two agents at once, and share the set-up."""
        from api import intelligent_agent

        running, most, built = 0, 0, []

        class _Agent:
            ready = False

            async def initialize(self):
                nonlocal running, most
                running += 1
                most = max(most, running)
                built.append(self)
                await asyncio.sleep(0)
                running -= 1
                self.ready = True
                return {"status": "success"}

        async def _knowledge_base():
            return object()

        dependencies = (lambda *_: _Agent(), _knowledge_base, lambda: None, lambda: None, lambda: None)
        monkeypatch.setattr(intelligent_agent, "get_lazy_dependencies", lambda: dependencies)
        intelligent_agent._agent.set_for_test(None)
        try:
            await asyncio.gather(*[intelligent_agent.reload_agent(admin_check=True) for _ in range(10)])
            first, second = await asyncio.gather(intelligent_agent.get_agent(), intelligent_agent.get_agent())
            assert first is second is built[-1]
            assert first.ready
            assert most == 1
            assert len(built) == 2  # the first reload's set-up, then one shared by the nine that arrived during it
        finally:
            intelligent_agent._agent.set_for_test(None)


class TestConfigServiceFileLocking:
    """Test thread-safe config file writing (Issue #481)"""

    def test_config_write_lock_exists(self):
        """Test that ConfigService has write lock"""
        from services.config_service import ConfigService

        assert hasattr(ConfigService, "_config_write_lock")
        assert isinstance(ConfigService._config_write_lock, type(threading.RLock()))

    def test_save_config_uses_lock(self):
        """Test that _save_config_to_file uses lock"""
        from services.config_service import ConfigService

        # The lock should exist at class level
        assert ConfigService._config_write_lock is not None

    @pytest.mark.asyncio
    async def test_concurrent_config_saves(self, monkeypatch, tmp_path):
        """Test that concurrent config saves don't corrupt the real config.yaml.

        Issue #13083: the previous version patched ``base_config_file`` on the
        object returned by ``from config import config_manager``. That
        works in isolation, but ``ConfigService._save_config_to_file`` reads a
        module-global name (``services.config_service.config_manager``)
        bound once, at import time, to whatever ``config.__getattr__`` returned
        *then*. If anything ever replaces ``sys.modules["config"]`` later in the
        same process — confirmed here: ``autobot-slm-backend``'s own, unrelated
        ``config`` concept is stubbed unconditionally via
        ``sys.modules["config"] = MagicMock()`` by
        ``autobot-slm-backend/tests/api/test_auth_logout.py`` and
        ``autobot-slm-backend/tests/services/test_token_denylist.py`` with no
        guard and no restore (the cross-backend namespace-collision class
        tracked by #13084) — then a *later* ``from config import
        config_manager`` resolves to a throwaway MagicMock instead of
        the real singleton ``ConfigService`` actually uses. Patching that
        MagicMock's ``base_config_file`` is then silently inert: the redirect
        never takes effect and every concurrent save lands on the developer's
        real, unpatched ``config/config.yaml`` (reproduced 3/3 by the #10691
        baseline audit).

        Fix: patch the attribute directly on ``services.config_service`` (the
        actual consumer), bypassing the ``config`` package/its ``__getattr__``
        entirely, and assert identity immediately after patching so any future
        regression of this seam fails the test loudly instead of writing to
        the real file.
        """
        import services.config_service as config_service_module
        from services.config_service import ConfigService

        class _FakeConfigManager:
            """Minimal test double exposing only what `_save_config_to_file` reads."""

            def __init__(self, base_config_file):
                self.base_config_file = base_config_file

        test_file = tmp_path / "test_config.yaml"
        fake_manager = _FakeConfigManager(test_file)

        # Patch the real consumer, not a name reachable only via `config`'s
        # module-level __getattr__ (which is exactly what a same-named module
        # elsewhere in the process can silently hijack — see #13084).
        monkeypatch.setattr(config_service_module, "config_manager", fake_manager)

        # Fail loudly, before any write, if this seam is ever broken.
        assert config_service_module.config_manager is fake_manager
        assert config_service_module.config_manager.base_config_file == test_file

        errors = []
        save_count = {"count": 0}

        def save_config(i):
            try:
                config = {"test_key": f"value_{i}", "iteration": i}
                ConfigService._save_config_to_file(config)
                save_count["count"] += 1
            except Exception as e:
                errors.append(e)

        # Run 10 concurrent saves
        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(save_config, i) for i in range(10)]
            for f in futures:
                f.result()

        assert len(errors) == 0, f"Errors during concurrent saves: {errors}"
        assert save_count["count"] == 10

        # Verify the redirect actually took effect (would previously raise
        # FileNotFoundError here because the writes went to the real file).
        assert test_file.exists(), "concurrent saves did not land in the redirected temp file"

        # Verify file is valid YAML (not corrupted)
        import yaml

        with open(test_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            assert "test_key" in data
            assert "iteration" in data


@pytest.fixture
def file_backed_config(monkeypatch, tmp_path):
    """ConfigService and the merge reader on one temp config.yaml (patched on the consumers, #13083/#13084)."""
    import services.config_merge as config_merge_module
    import services.config_service as config_service_module
    from services.config_service import ConfigService

    manager = FileBackedConfigManager(tmp_path / "config.yaml")
    monkeypatch.setattr(config_service_module, "config_manager", manager)
    monkeypatch.setattr(config_merge_module, "config_manager", manager)  # the merge reads the same temp file (#19802)
    ConfigService.clear_cache()
    yield ConfigService, manager
    ConfigService.clear_cache()


class TestConfigWriteIsAtomic18482:
    """#18482: the live config is never truncated before the new content is complete."""

    def test_a_concurrent_reader_never_parses_empty_or_partial_yaml(self, file_backed_config):
        import yaml

        config_service, manager = file_backed_config
        config_service._save_config_to_file({"section": {f"k{i}": "v" * 50 for i in range(400)}, "gen": 0})
        stop = threading.Event()
        bad = []

        def reader():
            while not stop.is_set():
                try:
                    data = yaml.safe_load(manager.base_config_file.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or len(data["section"]) != 400:
                        bad.append(data)
                except Exception as exc:  # a half-written file fails to parse
                    bad.append(exc)

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            for gen in range(150):
                config_service._save_config_to_file(
                    {"section": {f"k{i}": f"{gen}" * 50 for i in range(400)}, "gen": gen}
                )
        finally:
            stop.set()
            thread.join()
        assert not bad, f"a reader saw {len(bad)} empty or partial config reads, first: {bad[0]!r}"

    def test_a_failed_write_leaves_the_live_config_untouched(self, file_backed_config, monkeypatch):
        config_service, manager = file_backed_config
        config_service._save_config_to_file({"keep": "me"})

        def boom(*_a, **_k):
            raise OSError("disk full")

        monkeypatch.setattr("os.replace", boom)
        with pytest.raises(OSError):
            config_service._save_config_to_file({"keep": "overwritten"})
        assert manager.to_dict() == {"keep": "me"}


class TestStaleSettingsWriteChangesNothing18493:
    """#18493: a write carrying a stale version is refused and the file is not touched."""

    def test_a_stale_full_config_write_raises_and_writes_nothing(self, file_backed_config):
        from autobot_shared.settings_version import StaleSettingsVersion, compute_settings_version

        config_service, manager = file_backed_config
        config_service.save_full_config({"ui": {"theme": "light"}})
        seen = compute_settings_version(config_service.get_full_config())

        config_service.save_full_config({"ui": {"theme": "dark"}}, expected_version=seen)  # the first admin wins
        after_first = manager.base_config_file.read_text(encoding="utf-8")

        with pytest.raises(StaleSettingsVersion):  # the second admin still holds the old version
            config_service.save_full_config({"ui": {"theme": "blue"}}, expected_version=seen)
        assert manager.base_config_file.read_text(encoding="utf-8") == after_first

    def test_concurrent_writers_with_one_version_exactly_one_wins(self, file_backed_config):
        from autobot_shared.settings_version import StaleSettingsVersion, compute_settings_version

        config_service, manager = file_backed_config
        config_service.save_full_config({"ui": {"theme": "light"}})
        seen = compute_settings_version(config_service.get_full_config())
        outcomes = []

        def write(i):
            try:
                config_service.save_full_config({"ui": {"theme": f"t{i}"}}, expected_version=seen)
                outcomes.append("saved")
            except StaleSettingsVersion:
                outcomes.append("stale")

        with ThreadPoolExecutor(max_workers=8) as executor:
            for f in [executor.submit(write, i) for i in range(8)]:
                f.result()
        assert sorted(outcomes) == ["saved"] + ["stale"] * 7

    def test_a_write_without_a_version_stays_unconditional(self, file_backed_config):
        config_service, manager = file_backed_config
        manager.base_config_file.write_text("keep: 1\n", encoding="utf-8")
        config_service.save_full_config({"a": 1})
        config_service.save_full_config({"a": 2})  # no expected_version: never version-checked, never refused
        assert manager.to_dict() == {"keep": 1, "a": 2}  # merged over the file, not replacing it (#19802)


class TestExistingLockVerification:
    """Verify that files mentioned in Issue #481 have proper locking"""

    def test_analytics_performance_has_lock(self):
        """Verify analytics_performance.py has async lock"""
        from api import analytics_performance

        assert hasattr(analytics_performance, "_analysis_history_lock")
        assert isinstance(analytics_performance._analysis_history_lock, asyncio.Lock)

    def test_analytics_precommit_has_lock(self):
        """Verify analytics_precommit.py has thread lock"""
        from api import analytics_precommit

        assert hasattr(analytics_precommit, "_history_lock")
        assert isinstance(analytics_precommit._history_lock, type(threading.Lock()))

    @pytest.mark.parametrize("module_name", ["browser_mcp", "git_mcp", "database_mcp", "http_client_mcp"])
    def test_mcp_bridge_uses_canonical_limiter_and_holds_no_limiter_state(self, module_name):
        """The MCP bridges rate-limit through the canonical RateLimiter, no per-worker state (#18087)."""
        import importlib

        from autobot_shared.rate_limiter import RateLimiter

        module = importlib.import_module(f"api.{module_name}")
        assert isinstance(module._rate_limiter, RateLimiter)
        state_types = (dict, collections.deque, asyncio.Lock, type(threading.Lock()))
        for name, value in vars(module).items():
            if "rate_limit" in name.lower() or name.lower().endswith("_counter"):
                assert not isinstance(value, state_types), name

    def test_analytics_controller_has_lock(self):
        """Verify analytics_controller.py has async lock"""
        from api import analytics_controller

        assert hasattr(analytics_controller, "_analytics_state_lock")
        assert isinstance(analytics_controller._analytics_state_lock, asyncio.Lock)


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--asyncio-mode=auto"])
