#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for the config-sync helpers in api/settings.py.

Covers Issue #3881 (allowlist + depth guard).

The endpoint itself (sync_config) requires live DB/auth/ConfigService
dependencies so it is tested via the helper functions:
  - _exceeds_depth       (#3881 depth guard)
  - _SYNC_ALLOWED_TOP_LEVEL_KEYS / _SYNC_MAX_DEPTH / _SYNC_MAX_PAYLOAD_BYTES
  - _compute_flat_diff   (regression guard)
  - _count_unchanged_keys
"""

from api import settings as settings_api
from api.settings import (
    _SYNC_ALLOWED_TOP_LEVEL_KEYS,
    _SYNC_MAX_DEPTH,
    _SYNC_MAX_PAYLOAD_BYTES,
    _compute_flat_diff,
    _count_unchanged_keys,
    _exceeds_depth,
)

# ---------------------------------------------------------------------------
# _exceeds_depth — Issue #3881
# ---------------------------------------------------------------------------


class TestExceedsDepth:
    """_exceeds_depth() rejects payloads that are nested too deeply."""

    def test_flat_dict_not_exceeded(self):
        assert _exceeds_depth({"a": 1, "b": 2}) is False

    def test_depth_at_limit_is_ok(self):
        # Build a dict nested exactly _SYNC_MAX_DEPTH levels deep.
        obj: dict = {}
        node = obj
        for _ in range(_SYNC_MAX_DEPTH):
            node["x"] = {}
            node = node["x"]
        node["leaf"] = "value"
        assert _exceeds_depth(obj) is False

    def test_depth_one_over_limit_is_exceeded(self):
        # One extra level beyond the limit must trigger the guard.
        obj: dict = {}
        node = obj
        for _ in range(_SYNC_MAX_DEPTH + 1):
            node["x"] = {}
            node = node["x"]
        node["leaf"] = "value"
        assert _exceeds_depth(obj) is True

    def test_non_dict_value_not_counted_as_depth(self):
        assert _exceeds_depth({"a": [1, 2, 3]}) is False
        assert _exceeds_depth({"a": "string"}) is False
        assert _exceeds_depth({"a": 42}) is False

    def test_empty_dict_is_fine(self):
        assert _exceeds_depth({}) is False


# ---------------------------------------------------------------------------
# Allowlist constants — Issue #3881
# ---------------------------------------------------------------------------


class TestAllowlistConstants:
    """Sanity-check that the allowlist contains expected keys and excludes others."""

    def test_known_valid_keys_are_present(self):
        for key in ("backend", "memory", "logging", "security", "ui", "chat"):
            assert key in _SYNC_ALLOWED_TOP_LEVEL_KEYS, f"'{key}' missing from allowlist"

    def test_internal_keys_are_absent(self):
        """Internal / runtime keys that must never be synced."""
        for key in ("__runtime__", "auth", "jwt", "tokens", "password"):
            assert key not in _SYNC_ALLOWED_TOP_LEVEL_KEYS, f"'{key}' should not be in the allowlist"

    def test_max_depth_is_reasonable(self):
        assert _SYNC_MAX_DEPTH >= 4, "Max depth must accommodate real nested configs"

    def test_max_payload_is_positive(self):
        assert _SYNC_MAX_PAYLOAD_BYTES > 0


# ---------------------------------------------------------------------------
# _compute_flat_diff — regression guard
# ---------------------------------------------------------------------------


class TestComputeFlatDiff:
    """_compute_flat_diff() returns correct leaf-level diff."""

    def test_no_change_returns_empty(self):
        cfg = {"a": 1, "b": {"c": 2}}
        assert _compute_flat_diff(cfg, cfg) == {}

    def test_added_key_detected(self):
        before = {"a": 1}
        after = {"a": 1, "b": 2}
        diff = _compute_flat_diff(before, after)
        assert "b" in diff
        assert diff["b"]["before"] is None
        assert diff["b"]["after"] == 2

    def test_changed_nested_key_uses_dot_notation(self):
        before = {"mem": {"redis": {"host": "old"}}}
        after = {"mem": {"redis": {"host": "new"}}}
        diff = _compute_flat_diff(before, after)
        assert "mem.redis.host" in diff

    def test_unchanged_nested_key_not_in_diff(self):
        before = {"a": {"b": 1, "c": 2}}
        after = {"a": {"b": 1, "c": 99}}
        diff = _compute_flat_diff(before, after)
        assert "a.b" not in diff
        assert "a.c" in diff


# ---------------------------------------------------------------------------
# _count_unchanged_keys — regression guard
# ---------------------------------------------------------------------------


class TestCountUnchangedKeys:
    def test_all_changed(self):
        incoming = {"a": 1}
        changed = {"a": {"before": 0, "after": 1}}
        assert _count_unchanged_keys(incoming, changed) == 0

    def test_none_changed(self):
        incoming = {"a": 1, "b": 2}
        assert _count_unchanged_keys(incoming, {}) == 2

    def test_partial_change(self):
        incoming = {"a": 1, "b": 2, "c": 3}
        changed = {"b": {"before": 0, "after": 2}}
        result = _count_unchanged_keys(incoming, changed)
        # 3 total leaf keys, 1 changed → 2 unchanged
        assert result == 2


def test_the_sync_endpoint_has_no_writer_of_its_own():
    """#23717: ``settings.json`` is written under its lock by ``config.settings_merge``, never from here."""
    assert not hasattr(settings_api, "_atomic_write_json")
