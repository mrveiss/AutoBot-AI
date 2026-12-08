#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Configuration Validation and Testing Script
Tests centralized configuration system and validates all config values

#15189: ``test_config_values``, ``test_config_manager`` and
``test_config_validation`` each wrapped their assertions in
``try: ... except Exception: return False``. ``except Exception`` catches
``AssertionError``, so every assertion in those three was inert — the function
returned on both branches and reported the same verdict whichever way it went.
The wrappers are gone and the assertions now propagate.

The driver contract is unchanged, because ``main()`` below already wraps every
call in its own ``try/except`` and records a crash as a failed test. The only
difference is that a broken assertion is now one of the things it records,
instead of being converted to a quiet ``False`` at the point it fired — and the
traceback names the assertion rather than being discarded.

#15255: unwrapping the three handlers above did not just let assertions
propagate — it exposed that all three called an API the module under test had
already moved away from: ``config`` (``from config import config``) is the
SSOT ``autobot_shared.ssot_config`` singleton, not the runtime
``ConfigManager`` that ``.get``/``.get_llm_config``/``.get_redis_config``/
``.validate_config`` live on, and ``API_TIMEOUT``/``REDIS_URL``/
``VNC_DISPLAY_PORT``/``VNC_CONTAINER_PORT`` were never exported by ``config``
at all. Fixed against the current shape (``config_manager`` for the manager
methods, the SSOT singleton's own attributes for the infra values) rather
than re-exporting the retired names. ``test_environment_overrides`` and
``test_config_performance`` carried the same ``config``/``config_manager``
mix-up, hidden a different way: their own local ``try/except`` turned the
same ``AttributeError`` into ``return False``, which pytest never inspects
(only a raised exception fails a test), so they read as green under both
this driver's crash-catch and a direct ``pytest`` run. Both are fixed the
same way and no longer swallow a real config error.
"""

import logging
import os
import re
import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# #14518: the ``src.`` package prefix this script once imported from is a pre-restructure
# path that no longer exists (src/unified_config.py was a re-export wrapper deleted by
# 441649af66 in favour of the ``config`` package, and src/ later became autobot-backend/).
# autobot-backend was also never on sys.path, and `autobot_shared` lives at the repository
# root, which is not on the path when this script runs standalone (#18094, #18289). Both go
# on the path the way the other operator entry points in this tree do (#14129); #17918 merged
# the two separate root bootstraps that each defined _REPO_ROOT into this one.
_REPO_ROOT = Path(__file__).resolve().parents[3]
# Root first, then the backend, so the backend ends up ahead of the root on sys.path (each inserts at 0).
for _root in (_REPO_ROOT, _REPO_ROOT / "autobot-backend"):  # `autobot_shared` (#18289), and the backend
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

# Setup logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

#: Hard ceiling for the average config access in test_config_performance (ms).
_MAX_AVG_ACCESS_MS = 50.0
#: The frontend's single config module (#17918; ``autobot-vue/src/config/environment.js`` is gone).
_FRONTEND_CONFIG = Path("autobot-frontend/src/config/ssot-config.ts")
#: Public accessors the rest of the frontend imports from that module.
_FRONTEND_REQUIRED_EXPORTS = (
    "getConfig",
    "reloadConfig",
    "getBackendUrl",
    "getApiBase",
    "getWebsocketUrl",
    "getApiTimeout",
)


def test_config_imports():
    """Test that configuration imports work correctly"""
    logger.info("Testing configuration imports...")

    # #17918: an ImportError now propagates and fails the test; it used to be
    # caught and turned into ``return False``, which pytest reads as a pass.
    import config
    from autobot_shared.ssot_config import config as ssot_config

    assert config.config_manager is not None, "config.config_manager should be exported"
    assert ssot_config is not None, "the SSOT config singleton should import"
    logger.info("   All configuration imports successful")


def test_config_values():
    """Test configuration values are properly loaded.

    #15255: ``API_TIMEOUT``, ``REDIS_URL``, ``VNC_DISPLAY_PORT``,
    ``VNC_CONTAINER_PORT`` and ``get_vnc_display_port`` were never exported by
    ``config`` (autobot-backend/config/__init__.py) -- this raised
    ``ImportError`` before a single assertion ran. Infrastructure values
    (Redis URL, the legacy-ms API timeout) now live on the SSOT
    ``autobot_shared.ssot_config.config`` singleton, not on the ``config``
    package's compat constants. There is also only one VNC port surface left
    (``ssot_config.port.vnc`` / ``browser_vnc_url``, an HTTP noVNC URL) --
    the old dual display/container port selection is gone, so the assertions
    below check what the current API actually provides instead of restoring
    the retired names.
    """
    logger.info("Testing configuration values...")

    from autobot_shared.ssot_config import config as ssot_config

    assert ssot_config.backend_url.startswith("http"), "backend_url should start with http"
    assert ssot_config.redis_url.startswith("redis"), "redis_url should start with redis"
    assert ssot_config.ollama_url.startswith("http"), "ollama_url should start with http"
    assert isinstance(ssot_config.timeout.api, int), "timeout.api should be integer"
    vnc_url = ssot_config.browser_vnc_url
    assert isinstance(ssot_config.port.vnc, int), "VNC port should be integer"
    assert vnc_url.startswith("http://"), "VNC URL should start with http://"
    assert f":{ssot_config.port.vnc}/" in vnc_url, "VNC URL should embed the VNC port"
    _log_infra_values(ssot_config)


def _log_infra_values(ssot_config):
    """Log the infrastructure values test_config_values checked."""
    logger.info("   BACKEND_URL: %s", ssot_config.backend_url)
    logger.info("   REDIS_URL: %s", ssot_config.redis_url)
    logger.info("   OLLAMA_URL: %s", ssot_config.ollama_url)
    logger.info("   API_TIMEOUT: %dms", ssot_config.timeout.api)
    logger.info("   VNC_PORT: %d", ssot_config.port.vnc)
    logger.info("   VNC_URL: %s", ssot_config.browser_vnc_url)


def test_config_manager():
    """Test configuration manager functionality.

    #15255: ``from config import config`` binds the SSOT
    ``autobot_shared.ssot_config`` singleton (a pydantic settings object),
    not the runtime ``ConfigManager`` -- it has no ``.get``/``.get_nested``/
    ``.get_llm_config``/``.get_redis_config``. Those methods are the
    ``ConfigManager`` singleton's job, reached via ``from config import
    config_manager`` (see e.g. ``agents/web_researcher.py``).
    """
    logger.info("Testing configuration manager...")

    from config import config_manager

    backend_config = config_manager.get("backend", {})
    llm_config = config_manager.get_llm_config()
    redis_config = config_manager.get_redis_config()
    assert isinstance(backend_config, dict), "Backend config should be dict"
    assert isinstance(llm_config, dict), "LLM config should be dict"
    assert isinstance(redis_config, dict), "Redis config should be dict"

    nested_value = config_manager.get_nested("backend.server_host", "default")
    assert nested_value is not None, "Nested config access should work"

    logger.info("   Configuration manager operational")
    logger.info("   Backend config keys: %d", len(backend_config))
    logger.info("   LLM config keys: %d", len(llm_config))
    logger.info("   Redis config keys: %d", len(redis_config))


def test_environment_overrides():
    """Test environment variable overrides work.

    #15255-adjacent: same disease as ``test_config_manager`` (``config`` is
    the SSOT singleton, which has no ``.reload()`` -- that lives on
    ``autobot_shared.ssot_config.reload_config()``). Was invisible under
    pytest because the ``except Exception: return False`` here swallows the
    ``AttributeError`` into a return value pytest never inspects (only a
    raised exception fails a test). Env var is now restored in ``finally``
    so a failure here can't leak state into later tests.
    """
    logger.info("Testing environment variable overrides...")

    from autobot_shared.ssot_config import config as ssot_config
    from autobot_shared.ssot_config import reload_config

    # #17918: the retired ``AUTOBOT_API_BASE_URL`` was never read by the SSOT; ``AUTOBOT_BACKEND_PORT``
    # (``PortConfig.backend``) is the documented override validate_configuration.py also drives.
    test_port = 9999
    original = os.environ.get("AUTOBOT_BACKEND_PORT")
    os.environ["AUTOBOT_BACKEND_PORT"] = str(test_port)
    try:
        reload_config()
        assert ssot_config.port.backend == test_port, (
            f"AUTOBOT_BACKEND_PORT override not applied: got {ssot_config.port.backend}, " f"expected {test_port}"
        )
        logger.info("   Environment override successful: port.backend=%d", ssot_config.port.backend)
    finally:
        _restore_env("AUTOBOT_BACKEND_PORT", original)
        reload_config()


def _restore_env(name, original):
    """Put env var ``name`` back to ``original`` (None means it was unset)."""
    if original is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = original


def test_config_validation():
    """Test configuration validation functionality.

    #15255: ``config.validate_config()`` fails the same way as
    ``test_config_manager`` -- ``validate_config`` is a ``ConfigManager``
    method (``config/validation.py``), not one the SSOT singleton has.
    """
    logger.info("Testing configuration validation...")

    from config import config_manager

    validation_result = config_manager.validate_config()

    assert isinstance(validation_result, dict), "Validation should return dict"
    assert "config_loaded" in validation_result, "Should include config_loaded status"

    logger.info("   Configuration validation operational")
    logger.info(
        "   Validation status: %s",
        validation_result.get("config_loaded", "unknown"),
    )

    if validation_result.get("issues"):
        logger.warning("   Configuration issues found: %d", len(validation_result["issues"]))
        for issue in validation_result["issues"][:3]:  # Show first 3 issues
            logger.warning("      - %s", issue)
    else:
        logger.info("   No configuration issues found")


def test_config_performance():
    """Test configuration access performance.

    #15255-adjacent: same ``config`` vs ``config_manager`` disease as
    ``test_config_manager``, invisible under pytest for the same
    return-value-not-inspected reason as ``test_environment_overrides``
    above. The outer ``try/except`` swallowed the real ``AttributeError``
    on every call; it is gone now that the call is correct.
    """
    logger.info("Testing configuration performance...")

    from config import config_manager

    # Test repeated access speed
    start_time = time.time()
    for _ in range(1000):
        config_manager.get("backend", {})
        config_manager.get_llm_config()
        config_manager.get_redis_config()
    duration = time.time() - start_time

    avg_time_ms = (duration / 1000) * 1000

    # #17918: a warning-only branch could never fail. The bound is generous (50x
    # the 1ms target) so it catches a real regression without flaking on a busy CI box.
    assert avg_time_ms < _MAX_AVG_ACCESS_MS, f"config access too slow: {avg_time_ms:.2f}ms avg"
    if avg_time_ms >= 1.0:
        logger.warning("   Configuration access slower than the 1ms target: %.2fms avg", avg_time_ms)
    else:
        logger.info("   Configuration access performance good: %.2fms avg", avg_time_ms)


def test_frontend_config():
    """The frontend's SSOT config module exists and exports its public accessors.

    #17918: the old target, ``autobot-vue/src/config/environment.js``, was
    replaced by ``autobot-frontend/src/config/ssot-config.ts``. That module has
    no ``API_CONFIG``/``ENDPOINTS``/``validateApiConnection`` any more; the
    contract callers rely on is the ``get*`` accessor set listed above.
    """
    logger.info("Testing frontend configuration...")

    path = _REPO_ROOT / _FRONTEND_CONFIG
    assert path.is_file(), f"Frontend config file not found: {_FRONTEND_CONFIG}"
    content = path.read_text(encoding="utf-8")

    missing = [
        name
        for name in _FRONTEND_REQUIRED_EXPORTS
        if not re.search(rf"^export (?:async )?function {name}\b", content, re.MULTILINE)
    ]
    assert not missing, f"Frontend config missing exports: {missing}"
    assert re.search(r"^export default ", content, re.MULTILINE), "missing default export"

    logger.info("   Frontend config exists and exports %d accessors", len(_FRONTEND_REQUIRED_EXPORTS))


#: The tests main() drives, in order, with their display names.
_TESTS = (
    ("Config Imports", test_config_imports),
    ("Config Values", test_config_values),
    ("Config Manager", test_config_manager),
    ("Environment Overrides", test_environment_overrides),
    ("Config Validation", test_config_validation),
    ("Config Performance", test_config_performance),
    ("Frontend Config", test_frontend_config),
)


def _run_tests(tests):
    """Run each test; return [(name, passed)]. A test fails by raising (#17918); it returns nothing."""
    results = []
    for test_name, test_func in tests:
        logger.info("Running: %s", test_name)
        try:
            test_func()
            results.append((test_name, True))
        except Exception as e:
            logger.error("   Test failed: %s", e)
            results.append((test_name, False))
    return results


def _log_summary(results):
    """Log one PASS/FAIL line per test and the overall count."""
    logger.info("=" * 50)
    logger.info("CONFIGURATION TEST SUMMARY")
    logger.info("=" * 50)
    for test_name, success in results:
        logger.info("%s %s", "PASS" if success else "FAIL", test_name)
    passed = sum(1 for _, success in results if success)
    logger.info("Overall: %d/%d tests passed", passed, len(results))


def main():
    """Run all configuration tests; exit status 0 only if every test passed."""
    logger.info("Configuration Validation and Testing")
    logger.info("=" * 50)
    results = _run_tests(_TESTS)
    _log_summary(results)
    if all(success for _, success in results):
        logger.info("All configuration tests passed!")
        return 0
    logger.warning("Some configuration tests failed")
    return 1


if __name__ == "__main__":
    sys.exit(main())
