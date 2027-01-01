#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for config/validation.py — Issue #3880.

Covers the two bugs fixed in #3880:
1. ``if not value`` falsely rejected falsy-but-valid values (0, False, "0", "").
2. ``memory.redis.host`` was unconditionally required; it must be gated on
   ``memory.redis.enabled``.
"""

import os
import sys
from typing import Any, Dict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.validation import validate_startup_config

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _base_config(**overrides: Any) -> Dict[str, Any]:
    """Return a minimal valid config, with optional dot-notation overrides applied."""
    cfg: Dict[str, Any] = {
        "backend": {
            "server_host": "0.0.0.0",  # nosec B104  # intentional bind to all interfaces for service/test
            "server_port": 8001,
        },
        "memory": {
            "redis": {
                "host": "127.0.0.1",
                "port": 6379,
            }
        },
    }
    for dotted, val in overrides.items():
        parts = dotted.split(".")
        node = cfg
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = val
    return cfg


# ---------------------------------------------------------------------------
# 1.  Truthiness fix — values of 0, False, "0", "" must NOT be rejected
# ---------------------------------------------------------------------------


class TestFalsyValidValues:
    """Ensure ``is None`` (not truthiness) is used for required-key checks."""

    def test_server_host_numeric_string_zero(self):
        """'0' is an unusual but syntactically valid host; must not be rejected."""
        cfg = _base_config(**{"backend.server_host": "0"})
        result = validate_startup_config(cfg)
        host_errors = [e for e in result.errors if "server_host" in e]
        assert host_errors == [], f"Unexpected errors: {host_errors}"

    def test_server_host_empty_string_is_still_present(self):
        """An empty string is not None — it is present (albeit unusual)."""
        cfg = _base_config(**{"backend.server_host": ""})
        result = validate_startup_config(cfg)
        host_errors = [e for e in result.errors if "server_host" in e]
        assert host_errors == [], "Empty string must not be treated as missing; got: " + str(host_errors)

    def test_redis_host_zero_string_not_rejected(self):
        """Redis host of '0' must not trigger a missing-key error."""
        cfg = _base_config(**{"memory.redis.host": "0"})
        result = validate_startup_config(cfg)
        redis_errors = [e for e in result.errors if "redis.host" in e]
        assert redis_errors == [], f"Unexpected errors: {redis_errors}"

    def test_server_host_is_no_longer_required(self):
        """GH#9232 removed backend.server_host from the required set.

        _REQUIRED_CONFIG_KEYS is now empty (validation.py) because server_host
        defaults to 0.0.0.0 in config/defaults.py. These two cases previously
        asserted it WAS required and so failed on every run.
        """
        for mutate in (
            lambda c: c["backend"].__setitem__("server_host", None),
            lambda c: c["backend"].pop("server_host"),
        ):
            cfg = _base_config()
            mutate(cfg)
            result = validate_startup_config(cfg)
            assert [e for e in result.errors if "server_host" in e] == []

    def test_conditionally_required_key_uses_is_none_not_truthiness(self):
        """The is-None-vs-falsy invariant this class exists for, on a key that
        IS still required.

        memory.redis.host is required, and validation.py gates it on `if value is None`. So None/absent must
        error, while a falsy-but-present value ('0', tested above) must not —
        which is exactly the distinction #9232 left untested once server_host
        stopped being required.
        """
        for mutate in (
            lambda c: c["memory"]["redis"].__setitem__("host", None),
            lambda c: c["memory"]["redis"].pop("host"),
        ):
            cfg = _base_config()
            mutate(cfg)
            result = validate_startup_config(cfg)
            assert len([e for e in result.errors if "redis.host" in e]) == 1


# ---------------------------------------------------------------------------
# 2.  Redis is a required service (#23734)
# ---------------------------------------------------------------------------


class TestRedisHostRequirement:
    """memory.redis.host is required whatever an old settings file says."""

    def test_host_present_is_valid(self):
        result = validate_startup_config(_base_config())
        assert [e for e in result.errors if "redis.host" in e] == []

    def test_a_retired_enabled_false_does_not_excuse_a_missing_host(self):
        cfg = _base_config(**{"memory.redis.enabled": False})
        del cfg["memory"]["redis"]["host"]
        result = validate_startup_config(cfg)
        assert len([e for e in result.errors if "redis.host" in e]) == 1


# ---------------------------------------------------------------------------
# 3.  Fully valid minimal config must produce zero errors
# ---------------------------------------------------------------------------


def test_valid_config_produces_no_errors():
    cfg = _base_config()
    result = validate_startup_config(cfg)
    assert result.valid is True
    assert result.errors == []
