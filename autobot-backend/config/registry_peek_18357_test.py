# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``ConfigRegistry.peek`` answers from memory: no Redis read, nothing stored (#18357)."""

import pytest

from config.registry import ConfigRegistry


def test_peek_reads_no_redis_and_stores_nothing(monkeypatch):
    for name in ("_cache", "_cache_timestamps", "_miss_timestamps"):
        monkeypatch.setattr(ConfigRegistry, name, {})
    for name in ("_get_redis", "_fetch_from_redis", "_request_read"):
        monkeypatch.setattr(ConfigRegistry, name, classmethod(lambda cls, *_: pytest.fail("peek reached Redis")))
    monkeypatch.setenv("AUTOBOT_VM_OLLAMA", "10.0.0.7")

    assert ConfigRegistry.peek("vm.ollama", "unused") == "10.0.0.7"
    assert ConfigRegistry._cache == {}

    ConfigRegistry._cache["vm.ollama"] = "10.0.0.6"  # what an earlier get left, expired or not
    assert ConfigRegistry.peek("vm.ollama", "unused") == "10.0.0.6"
