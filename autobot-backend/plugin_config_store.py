# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Persisted plugin configuration (Redis ``plugin:config:<name>``), shared by the routes and the startup loader.

A backend restart (#22946) re-imports every admitted plugin at boot; the loader hands each one the configuration
saved here, so a plugin that reads ``self.config`` while initialising gets the same values it had before.
"""

import json
from typing import Dict

from autobot_shared.redis_client import get_async_redis_client


def _key(plugin_name: str) -> str:
    return f"plugin:config:{plugin_name}"


async def save_plugin_config(plugin_name: str, config: Dict) -> None:
    """Save plugin configuration to Redis."""
    redis = await get_async_redis_client(database="main")
    await redis.set(_key(plugin_name), json.dumps(config))


async def load_plugin_config(plugin_name: str) -> Dict | None:
    """Load plugin configuration from Redis (``None`` when none was saved)."""
    redis = await get_async_redis_client(database="main")
    data = await redis.get(_key(plugin_name))
    return json.loads(data) if data else None
