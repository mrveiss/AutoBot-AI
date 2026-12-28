# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hello Plugin - Simple Example

Demonstrates basic plugin structure and lifecycle.
Issue #730 - Plugin SDK example.
"""

import logging
from typing import Dict, Optional

from autobot_shared.plugin_sdk.route_contract import PackageRequest
from autobot_shared.plugin_sdk.route_registry import RouteRegistry
from plugin_sdk.base import BasePlugin, PluginManifest

logger = logging.getLogger(__name__)


class HelloPlugin(BasePlugin):
    """Simple hello world plugin."""

    def __init__(self, manifest: PluginManifest, config: Optional[Dict] = None):
        """Initialize hello plugin."""
        super().__init__(manifest, config)
        self.greeting = config.get("greeting", "Hello from plugin!") if config else "Hello from plugin!"

    async def initialize(self) -> None:
        """Initialize plugin resources."""
        self._logger.info("Hello Plugin initializing...")
        self._logger.info("Greeting message: %s", self.greeting)
        RouteRegistry().register("GET", "/greeting", self.greet, plugin_name=self.manifest.name)
        self._logger.info("Hello Plugin initialized successfully!")

    async def greet(self, request: PackageRequest) -> Dict[str, str]:
        """GET /api/packages/hello-plugin/greeting, for any signed-in user."""
        return {"greeting": self.greeting}

    async def shutdown(self) -> None:
        """Clean up plugin resources."""
        self._logger.info("Hello Plugin shutting down...")
        self._logger.info("Goodbye from Hello Plugin!")

    async def enable(self) -> None:
        """Enable plugin."""
        await super().enable()
        self._logger.info("Hello Plugin enabled with greeting: %s", self.greeting)

    async def disable(self) -> None:
        """Disable plugin."""
        await super().disable()
        self._logger.info("Hello Plugin disabled")

    def say_hello(self) -> str:
        """Public method for saying hello."""
        return self.greeting


# Export plugin class
Plugin = HelloPlugin
