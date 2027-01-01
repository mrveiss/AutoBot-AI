# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The shared pools ask for RESP2: redis-py 8 would otherwise change what raw ``FT.*`` commands return (#21282)."""

from autobot_shared.redis_management.config import RedisDbConfig
from autobot_shared.redis_management.connection_manager import RedisConnectionManager


def _manager() -> RedisConnectionManager:
    # Only the pool builders are exercised; they read nothing but the keepalive options.
    manager = object.__new__(RedisConnectionManager)
    manager._tcp_keepalive_options = {}
    return manager


def _config() -> RedisDbConfig:
    return RedisDbConfig(name="main", db=0, host="127.0.0.1")


def test_the_sync_pool_asks_for_resp2():
    assert _manager().build_sync_pool("main", _config()).connection_kwargs["protocol"] == 2


def test_the_async_pool_asks_for_resp2():
    assert _manager()._build_async_pool_params(_config(), "main")["protocol"] == 2
