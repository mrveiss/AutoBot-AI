# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Plugin PluginCapability System

PluginCapability-based security for plugins: declaration, enforcement, and audit logging.

Issue #9049 - Plugin capability manifest system.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from enum import Enum
from typing import Dict, List, Optional

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import set_capability_gate

from .capability_use import UsageRecorder

logger = get_logger(__name__)

#: How long an approval read from the host is trusted; every worker follows an approval within it.
GRANT_TTL_S = env_float_clamped("AUTOBOT_PLUGIN_GRANT_TTL_S", 5.0, min_v=0.0, max_v=300.0)

#: ``async (package name, what it declares) -> the capability values an administrator approved for that``.
GrantSource = Callable[[str, List[str]], Awaitable[Iterable[str]]]
_grant_source: GrantSource | None = None


def set_grant_source(source: GrantSource | None) -> None:
    """The host's record of approvals; with none, nothing outside a trusted root is granted."""
    global _grant_source  # noqa: PLW0603 -- one host per process
    _grant_source = source


class PluginCapability(str, Enum):
    """Plugin capabilities that must be declared in the manifest.

    Each capability grants access to a specific AutoBot subsystem or resource.
    Plugins must declare all required capabilities in plugin.json.
    """

    # Knowledge Base access
    KB_READ = "kb:read"
    KB_WRITE = "kb:write"
    KB_ADMIN = "kb:admin"

    # LLM/AI access
    LLM_CALL = "llm:call"
    LLM_EMBEDDING = "llm:embedding"
    LLM_FINE_TUNE = "llm:fine_tune"

    # Filesystem access
    FS_READ = "filesystem:read"
    FS_WRITE = "filesystem:write"
    FS_DELETE = "filesystem:delete"

    # Network access
    NETWORK_OUTBOUND = "network:outbound"
    NETWORK_INBOUND = "network:inbound"

    # Database access
    DB_READ = "database:read"
    DB_WRITE = "database:write"
    DB_ADMIN = "database:admin"

    # Agent/task access
    AGENT_READ = "agent:read"
    AGENT_EXECUTE = "agent:execute"
    AGENT_ADMIN = "agent:admin"

    # System access
    SYSTEM_ENV = "system:env"
    SYSTEM_PROCESS = "system:process"
    SYSTEM_ADMIN = "system:admin"

    # Redis access
    REDIS_READ = "redis:read"
    REDIS_WRITE = "redis:write"

    # Workflow access
    WORKFLOW_READ = "workflow:read"
    WORKFLOW_EXECUTE = "workflow:execute"


class TrustTier(str, Enum):
    """Plugin trust tiers for community marketplace.

    Determines default capability permissions and operator warnings.
    """

    OFFICIAL = "official"  # Built by AutoBot core team
    VERIFIED = "verified"  # Reviewed and approved by AutoBot team
    COMMUNITY = "community"  # Community-submitted, unverified
    UNVERIFIED = "unverified"  # Newly uploaded, not yet reviewed


class CapabilityError(PermissionError):
    """Raised when a plugin attempts an undeclared capability."""

    plugin_name: str
    capability: PluginCapability
    message: str

    def __init__(self, plugin_name: str, capability: PluginCapability, message: str = ""):
        self.plugin_name = plugin_name
        self.capability = capability
        self.message = message or f"Plugin '{plugin_name}' lacks capability '{capability.value}'"
        super().__init__(self.message)


class CapabilityChecker:
    """Enforces capability declarations and logs usage.

    Singleton service that validates plugin capability usage at runtime
    and records it in an audit log (:mod:`.capability_use`).

    Code in this process is not contained by it: it is a promise a package makes, checked where the base
    hands something out and recorded. It is not a sandbox.

    Issue #9049, #17459.
    """

    _instance: Optional[CapabilityChecker] = None
    _instance_lock = threading.Lock()

    def __new__(cls) -> CapabilityChecker:
        """Ensure singleton instance (double-checked locking, #11637)."""
        if cls._instance is None:
            # get_logger takes LoggingManager's lock — keep foreign locking
            # outside our locked region (idempotent, safe to pre-compute).
            logger_for_instance = get_logger(__name__)
            with cls._instance_lock:
                if cls._instance is None:
                    cls._granted_capabilities: Dict[str, List[PluginCapability]] = {}
                    #: Every package ever loaded here and what it declares; it stays one after it is unloaded.
                    cls._declared: Dict[str, List[PluginCapability]] = {}
                    cls._read_at: Dict[str, float] = {}
                    cls._recorder = UsageRecorder()
                    cls._logger = logger_for_instance
                    cls._instance = super().__new__(cls)
        return cls._instance

    def grant_capabilities(
        self,
        plugin_name: str,
        capabilities: List[PluginCapability],
    ) -> None:
        """Grant capabilities to a plugin after operator approval.

        Args:
            plugin_name: Plugin identifier
            capabilities: List of capabilities to grant
        """
        self._granted_capabilities[plugin_name] = capabilities
        self._logger.info(
            "Granted capabilities to plugin '%s': %s",
            plugin_name,
            [cap.value for cap in capabilities],
        )

    async def admit(self, plugin_name: str, declared: List[PluginCapability], *, trusted: bool) -> None:
        """Make *plugin_name* a package subject to its grants; a *trusted* one is granted what it declares."""
        self._declared[plugin_name] = [] if trusted else list(declared)
        self._granted_capabilities[plugin_name] = list(declared) if trusted else []
        self._read_at.pop(plugin_name, None)
        await self.refresh(plugin_name)

    async def refresh(self, plugin_name: str) -> None:
        """Read what an administrator approved, when the last read is older than the TTL.

        A read that fails keeps what is held, so it never adds a grant.
        """
        declared = self._declared.get(plugin_name)
        read_at = self._read_at.get(plugin_name)
        if not declared or _grant_source is None or (read_at is not None and time.monotonic() - read_at < GRANT_TTL_S):
            return
        self._read_at[plugin_name] = time.monotonic()
        try:
            approved = set(await _grant_source(plugin_name, sorted(cap.value for cap in declared)))
        except Exception as exc:  # noqa: BLE001 -- dispatch never fails on a read
            self._logger.warning("Approvals of package %s unreadable: %s", plugin_name, type(exc).__name__)
            return
        if self._declared.get(plugin_name) is declared:  # not revoked or admitted anew while this read was out
            self._granted_capabilities[plugin_name] = [cap for cap in declared if cap.value in approved]

    async def refresh_all(self) -> None:
        for plugin_name in list(self._declared):
            await self.refresh(plugin_name)

    def revoke_capabilities(self, plugin_name: str) -> None:
        """Revoke all capabilities for a plugin (on unload/uninstall).

        Args:
            plugin_name: Plugin identifier
        """
        if plugin_name in self._declared:
            self._declared[plugin_name] = []  # still a package, and nothing can be read back for it
        if self._granted_capabilities.pop(plugin_name, None):
            self._logger.info("Revoked all capabilities for plugin '%s'", plugin_name)

    def permits(self, plugin_name: str, capability: PluginCapability, operation: str) -> bool:
        """Whether *plugin_name* may do *operation*, recorded. A name that is no package is the base: yes."""
        if plugin_name not in self._declared:
            return True
        granted = capability in self._granted_capabilities.get(plugin_name, [])
        self._recorder.record(plugin_name, capability.value, operation, granted)
        return granted

    def require(self, plugin_name: str, capability: str, operation: str) -> None:
        """:meth:`permits`, raising ``CapabilityError``; the gate the base's own stores call."""
        if not self.permits(plugin_name, PluginCapability(capability), operation):
            raise CapabilityError(plugin_name, PluginCapability(capability))

    async def check(self, plugin_name: str, capability: PluginCapability, operation: str = "") -> None:
        """Refuse an ungranted capability, for a package or any other name, and write the record now.

        Raises:
            CapabilityError: If the plugin lacks the required capability
        """
        granted = capability in self._granted_capabilities.get(plugin_name, [])
        self._recorder.record(plugin_name, capability.value, operation, granted)
        await self._recorder.flush(plugin_name)
        if not granted:
            raise CapabilityError(plugin_name, capability)

    async def flush_audit(self) -> None:
        """Write the uses counted and not yet written in this process."""
        await self._recorder.flush()

    def get_granted_capabilities(self, plugin_name: str) -> List[PluginCapability]:
        """Get all capabilities granted to a plugin.

        Args:
            plugin_name: Plugin identifier

        Returns:
            List of granted capabilities
        """
        return self._granted_capabilities.get(plugin_name, [])

    def clear(self) -> None:
        """Forget every grant, package and count (for testing)."""
        self._granted_capabilities.clear()
        self._declared.clear()
        self._read_at.clear()
        type(self)._recorder = UsageRecorder()


set_capability_gate(lambda name, capability, operation: CapabilityChecker().require(name, capability, operation))
