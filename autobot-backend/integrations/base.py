# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Base Integration Framework (Issue #61)

Provides abstract base class and common utilities for all external
tool integrations. Each integration extends BaseIntegration and
implements connection testing, health checks, and tool-specific methods.
"""

from abc import ABC, abstractmethod
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List

from pydantic import BaseModel, Field

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.time_utils import now_utc

logger = get_logger(__name__)


class IntegrationStatus(str, Enum):
    """Status of an integration connection."""

    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ERROR = "error"
    CONFIGURING = "configuring"
    UNAUTHORIZED = "unauthorized"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


class IntegrationConfig(BaseModel):
    """Configuration for an external integration."""

    name: str = Field(..., description="Integration name")
    provider: str = Field(..., description="Provider identifier")
    enabled: bool = Field(True, description="Whether integration is active")
    base_url: str | None = Field(None, description="Base URL for the service")
    api_key: str | None = Field(None, description="API key (plaintext per-call value; this model does not store it)")
    api_secret: str | None = Field(
        None, description="API secret (plaintext per-call value; this model does not store it)"
    )
    token: str | None = Field(None, description="Auth token (plaintext per-call value; this model does not store it)")
    username: str | None = Field(None, description="Username for basic auth")
    password: str | None = Field(None, description="Password (plaintext per-call value; this model does not store it)")
    extra: Dict[str, Any] = Field(default_factory=dict, description="Provider-specific config")


class IntegrationHealth(BaseModel):
    """Health status response for an integration."""

    provider: str | None = None
    status: IntegrationStatus
    latency_ms: float | None = None
    message: str | None = None
    last_checked: datetime = Field(default_factory=now_utc)
    details: Dict[str, Any] = Field(default_factory=dict)


class IntegrationAction(BaseModel):
    """Describes an available action for an integration."""

    name: str
    description: str
    method: str = "GET"
    parameters: Dict[str, str] = Field(default_factory=dict)


class BaseIntegration(ABC):
    """Abstract base for all external tool integrations.

    Subclasses must implement:
    - test_connection() - verify credentials and connectivity
    - get_available_actions() - list supported operations
    - execute_action() - run a named action with parameters
    """

    def __init__(self, config: IntegrationConfig):
        self.config = config
        self.logger = get_logger(f"{__name__}.{config.provider}")
        self._status = IntegrationStatus.DISCONNECTED

    @property
    def status(self) -> IntegrationStatus:
        """Current connection status."""
        return self._status

    @property
    def provider(self) -> str:
        """Provider identifier."""
        return self.config.provider

    @abstractmethod
    async def test_connection(self) -> IntegrationHealth:
        """Test connectivity and return health status."""
        ...

    @abstractmethod
    def get_available_actions(self) -> List[IntegrationAction]:
        """Return list of actions this integration supports."""
        ...

    @abstractmethod
    async def execute_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a named action with given parameters."""
        ...

    async def _make_request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str] | None = None,
        json_data: Dict[str, Any] | None = None,
        timeout: float = _ssot_config.timeout.default_request,
    ) -> Dict[str, Any]:
        """Make an HTTP request to the external service.

        Helper for test_connection and execute_action.

        Issue #12979: routed through the shared pooled client instead of a
        per-request ``aiohttp.ClientSession``. Never raises on HTTP status —
        callers (including ``whatsapp_integration.py``) inspect the returned
        ``status_code`` themselves — so ``tracked_request()`` is used rather
        than ``get_json()``/``post_json()``, which would raise on non-2xx.
        """
        import aiohttp

        from autobot_shared.http_client import get_http_client
        from knowledge.connectors.base import instance_host_egress

        merged_headers = headers or {}
        if self.config.api_key:
            merged_headers.setdefault("Authorization", f"Bearer {self.config.api_key}")

        try:
            timeout_obj = aiohttp.ClientTimeout(total=timeout)
            # #13625 (Rule 8): the integration's configured base URL is operator
            # config, so the private-network opt-in applies. The Authorization
            # header above rides on this request, which is why it must not reach
            # an address egress policy forbids.
            async with get_http_client().tracked_request(
                method,
                url,
                headers=merged_headers,
                json=json_data,
                timeout=timeout_obj,
                guard_egress=instance_host_egress(),
            ) as resp:
                body = await resp.json()
                return {
                    "status_code": resp.status,
                    "body": body,
                    "headers": dict(resp.headers),
                }
        except aiohttp.ClientError as exc:
            self.logger.warning("Request to %s failed: %s", url, exc)
            return {"status_code": 0, "body": {}, "error": str(exc)}
