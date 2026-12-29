# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Plugin SDK Base Classes

Core plugin infrastructure including manifest schema, base plugin class,
and plugin registry for managing plugin lifecycle.

Issue #730 - Plugin SDK for extensible tool architecture.
Issue #6971 - PluginLoadError for declarative required_env validation.
Issue #9049 - Plugin capability manifest system.
Issue #23843 - A package's level, parent, base contract version and what it owns.
"""

from __future__ import annotations

import logging
import re
import threading
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Callable, Dict, List

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .capabilities import PluginCapability, TrustTier
from .route_contract import PackageRoute, refuse_overlaps

logger = logging.getLogger(__name__)

# Full semver 2.0.0 grammar (https://semver.org/#backusnaur-form-grammar):
# MAJOR.MINOR.PATCH, each a non-negative integer with no leading zeroes,
# optionally followed by a dot-separated pre-release (alphanumeric + '-',
# numeric identifiers may not have leading zeroes) and/or dot-separated
# build metadata (alphanumeric + '-', leading zeroes allowed). Issue #11652:
# the strictly-numeric X.Y.Z check rejected valid pre-releases like
# "1.0.0-beta" and "1.0.0-rc1" on every plugin install.
_SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-(0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


#: The name a package's ``extends`` uses for the base itself; no package may take it.
BASE_PACKAGE = "base"
#: The version of the plugin SDK's contract with packages, not the product's release number.
BASE_CONTRACT_VERSION = "1.2"
_CONTRACT_PATTERN = re.compile(r"^(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})$")  # short enough for int() to always read


def version_refusal(wanted: str, offered: str, contract: str) -> str | None:
    """Why *wanted* of *contract* is not served by *offered*: it needs the same major and no newer minor."""
    if _CONTRACT_PATTERN.match(wanted):
        major, minor = (int(part) for part in wanted.split("."))
        own_major, own_minor = (int(part) for part in offered.split("."))
        if major == own_major and minor <= own_minor:
            return None
    return f"needs {contract} version {wanted}, which this base ({offered}) does not support"


def base_version_refusal(wanted: str | None) -> str | None:
    """Why a package written for base contract *wanted* cannot load; None states no version."""
    return None if wanted is None else version_refusal(wanted, BASE_CONTRACT_VERSION, "base contract")


def is_package_name(name: str) -> bool:
    """Whether *name* has the form of a package name: alphanumeric with ``-`` or ``_``."""
    return name.replace("_", "").replace("-", "").isalnum()


class PackageLevel(str, Enum):
    """The level of a package, as ``docs/architecture/PLATFORM_MODEL.md`` defines them."""

    MODULE = "module"
    EXTENSION = "extension"
    PLUGIN = "plugin"


class PackageOwns(BaseModel):
    """What a package declares as its own, by name (#18015). Two enabled packages may not claim one entry."""

    model_config = ConfigDict(extra="forbid")

    routes: List[str] = Field(default_factory=list)
    pages: List[str] = Field(default_factory=list)
    settings: List[str] = Field(default_factory=list)
    permissions: List[str] = Field(default_factory=list)
    translations: List[str] = Field(default_factory=list)
    data_stores: List[str] = Field(default_factory=list)

    @field_validator("*")
    @classmethod
    def _entries(cls, value: List[str]) -> List[str]:
        """Entries are compared as exact strings once trimmed: none blank, none listed twice."""
        trimmed = [entry.strip() for entry in value]
        if not all(trimmed):
            raise ValueError("an owns entry must not be blank")
        if len(set(trimmed)) != len(trimmed):
            raise ValueError("an owns entry is listed twice")
        return trimmed


class ProvidedPoint(BaseModel):
    """What fills one connection point, and the version of the point's contract it was written for (#23844)."""

    model_config = ConfigDict(extra="forbid")

    target: str = Field(..., description="'dotted.module:attribute', inside the declaring package")
    contract: str = Field(..., description="'MAJOR.MINOR' of the point's contract")
    holds: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="For a point several packages fill: what this one provides, so it can be refused by name",
    )

    @field_validator("contract")
    @classmethod
    def _version(cls, value: str) -> str:
        if not _CONTRACT_PATTERN.match(value):
            raise ValueError("contract must be 'MAJOR.MINOR'")
        return value


class PluginLoadError(RuntimeError):
    """Raised when a plugin fails to load due to missing required configuration."""


class RequiredEnvVar(BaseModel):
    """
    Declares an environment variable a plugin needs at runtime.

    Used in PluginManifest.required_env to surface configuration requirements
    to operators and host UIs. Values are NEVER returned through the API —
    only the configured/missing state is reported.
    """

    name: str = Field(
        ...,
        description="Env var name, e.g. 'MY_PLUGIN_API_KEY'",
    )
    secret: bool = Field(
        False,
        description="If true, host UI hides the value from any preview surface",
    )
    required: bool = Field(
        False,
        description="If true, the plugin refuses to load when the var is missing",
    )
    description: str = Field(
        ...,
        min_length=1,
        description="One-line purpose of the variable",
    )
    docs_url: str | None = Field(
        None,
        description="URL where the credential is obtained",
    )
    obtain_steps: List[str] = Field(
        default_factory=list,
        description="Bullet list shown by the host settings UI",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Env-var names must be ASCII UPPER_SNAKE_CASE starting with a letter."""
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", v):
            raise ValueError(
                "Env var name must be ASCII UPPER_SNAKE_CASE starting with "
                "an uppercase letter (e.g. 'MY_PLUGIN_API_KEY')"
            )
        return v


class PluginStatus(str, Enum):
    """Plugin lifecycle status."""

    UNLOADED = "unloaded"
    LOADED = "loaded"
    ENABLED = "enabled"
    DISABLED = "disabled"
    ERROR = "error"


class PluginManifest(BaseModel):
    """
    Plugin manifest schema.

    Defines plugin metadata, dependencies, configuration, and capabilities.
    """

    name: str = Field(..., description="Unique plugin identifier")
    version: str = Field(..., description="Semantic version (e.g., 1.0.0)")
    display_name: str = Field(..., description="Human-readable plugin name")
    description: str = Field(..., description="Plugin description")
    kind: str = Field("plugin", description="Manifest kind — always 'plugin' for PluginManifest")
    author: str = Field(..., description="Plugin author")
    entry_point: str = Field("", description="Python module path; empty only when `provides` is all there is")
    dependencies: List[str] = Field(default_factory=list, description="Required plugin names")
    python_dependencies: List[str] = Field(
        default_factory=list,
        description="Required importable Python modules (#13966), checked with importlib.util.find_spec",
    )
    config_schema: Dict[str, Any] = Field(default_factory=dict, description="JSON schema for plugin configuration")
    hooks: List[str] = Field(default_factory=list, description="Hook names this plugin provides")
    required_env: List[RequiredEnvVar] = Field(
        default_factory=list,
        description="Environment variables this plugin needs at runtime",
    )

    # PluginCapability declarations (Issue #9049)
    capabilities: List[PluginCapability] = Field(
        default_factory=list,
        description="Required capabilities (e.g. kb:read, llm:call, network:outbound)",
    )
    trust_tier: TrustTier = Field(
        default=TrustTier.COMMUNITY,
        description="Plugin trust level: official, verified, community, unverified",
    )

    level: PackageLevel = Field(PackageLevel.PLUGIN, description="module, extension or plugin (#23843)")
    extends: str = Field(BASE_PACKAGE, description="Parent package name, or 'base'")
    base_version: str | None = Field(None, description="'MAJOR.MINOR' of the base contract it was written for")
    owns: PackageOwns = Field(default_factory=PackageOwns, description="What the package declares as its own")
    routes: List[PackageRoute] = Field(default_factory=list, description="HTTP routes it serves (#18015)")
    provides: Dict[str, ProvidedPoint] = Field(default_factory=dict, description="Connection points it fills (#23844)")

    @field_validator("version")
    @classmethod
    def validate_version(cls, v: str) -> str:
        """Validate full semantic version (semver.org): X.Y.Z[-pre][+build]."""
        if not _SEMVER_PATTERN.match(v):
            raise ValueError(
                "Version must be valid semver: X.Y.Z with optional "
                "-prerelease and/or +build metadata (e.g. '1.0.0', "
                "'1.0.0-beta', '1.0.0-rc.1+build.5')"
            )
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Validate plugin name format."""
        if not is_package_name(v) or v == BASE_PACKAGE:
            raise ValueError("Plugin name must be alphanumeric with - or _, and not 'base'")
        return v

    @field_validator("base_version")
    @classmethod
    def validate_base_version(cls, v: str | None) -> str | None:
        """'MAJOR.MINOR', or nothing."""
        if v is not None and not _CONTRACT_PATTERN.match(v):
            raise ValueError("base_version must be 'MAJOR.MINOR', each at most four digits")
        return v

    @field_validator("routes")
    @classmethod
    def validate_routes(cls, value: List[PackageRoute]) -> List[PackageRoute]:
        refuse_overlaps(value)
        return value

    @model_validator(mode="after")
    def validate_something_to_load(self) -> "PluginManifest":
        """A package either has code the loader imports, or declares what it provides."""
        if not self.entry_point and not self.provides:
            raise ValueError("entry_point is required unless the package declares what it provides")
        return self

    @model_validator(mode="after")
    def validate_parent(self) -> "PluginManifest":
        """A module extends only the base, an extension names another parent, nothing extends itself."""
        if not is_package_name(self.extends) or self.extends == self.name:
            raise ValueError("extends must name the base or another package")
        if self.level is PackageLevel.MODULE and self.extends != BASE_PACKAGE:
            raise ValueError("a module extends only the base")
        if self.level is PackageLevel.EXTENSION and self.extends == BASE_PACKAGE:
            raise ValueError("an extension must name its parent package")
        return self


class BasePlugin(ABC):
    """
    Abstract base class for all plugins.

    Plugins must inherit from this class and implement lifecycle methods.
    """

    #: What a plugin may read on itself; declared here so the public surface records it (#24017).
    manifest: PluginManifest
    config: Dict
    status: PluginStatus
    credential_resolver: Callable[[str], str] | None

    def __init__(self, manifest: PluginManifest, config: Dict | None = None) -> None:
        """
        Initialize plugin.

        Args:
            manifest: Plugin manifest
            config: Plugin configuration dictionary
        """
        self.manifest = manifest
        self.config = config or {}
        self.status = PluginStatus.UNLOADED
        self._logger = logging.getLogger(f"plugin.{manifest.name}")
        #: Scoped credential resolver injected by the host before ``initialize()``
        #: (#18094); ``None`` when the plugin runs standalone.
        self.credential_resolver = None

    @abstractmethod
    async def initialize(self) -> None:
        """
        Initialize plugin resources.

        Called when plugin is loaded. Should set up any required resources.
        """

    @abstractmethod
    async def shutdown(self) -> None:
        """
        Clean up plugin resources.

        Called when plugin is unloaded. Should release all resources.
        """

    async def enable(self) -> None:
        """
        Enable plugin.

        Called when plugin transitions from disabled to enabled state.
        Override to add custom enable logic.
        """
        self.status = PluginStatus.ENABLED
        self._logger.info("Plugin enabled: %s", self.manifest.name)

    async def disable(self) -> None:
        """
        Disable plugin.

        Called when plugin transitions from enabled to disabled state.
        Override to add custom disable logic.
        """
        self.status = PluginStatus.DISABLED
        self._logger.info("Plugin disabled: %s", self.manifest.name)

    async def reload(self) -> None:
        """
        Reload plugin.

        Default implementation: shutdown then initialize.
        Override for custom reload logic.
        """
        self._logger.info("Reloading plugin: %s", self.manifest.name)
        await self.shutdown()
        await self.initialize()

    def get_info(self) -> Dict[str, Any]:
        """Get plugin information."""
        return {
            "name": self.manifest.name,
            "version": self.manifest.version,
            "display_name": self.manifest.display_name,
            "description": self.manifest.description,
            "author": self.manifest.author,
            "status": self.status.value,
            "hooks": self.manifest.hooks,
            "config_schema": self.manifest.config_schema,
        }


class PluginRegistry:
    """
    Singleton registry for managing loaded plugins.

    Provides centralized plugin management and lifecycle control.
    """

    _instance: "PluginRegistry" | None = None
    _instance_lock = threading.Lock()
    _plugins: Dict[str, BasePlugin] = {}

    def __new__(cls):
        """Singleton pattern (double-checked locking, #11637)."""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def register(self, plugin: BasePlugin) -> None:
        """
        Register a plugin.

        Args:
            plugin: Plugin instance to register

        Raises:
            ValueError: If plugin name already registered
        """
        name = plugin.manifest.name
        if name in self._plugins:
            raise ValueError(f"Plugin already registered: {name}")

        self._plugins[name] = plugin
        logger.info("Registered plugin: %s v%s", name, plugin.manifest.version)

    def unregister(self, name: str) -> None:
        """
        Unregister a plugin.

        Args:
            name: Plugin name to unregister
        """
        if name in self._plugins:
            del self._plugins[name]
            logger.info("Unregistered plugin: %s", name)

    def get_plugin(self, name: str) -> BasePlugin | None:
        """
        Get plugin by name.

        Args:
            name: Plugin name

        Returns:
            Plugin instance or None if not found
        """
        return self._plugins.get(name)

    def get_all_plugins(self) -> Dict[str, BasePlugin]:
        """Get all registered plugins."""
        return self._plugins.copy()

    def get_enabled_plugins(self) -> Dict[str, BasePlugin]:
        """Get all enabled plugins."""
        return {name: plugin for name, plugin in self._plugins.items() if plugin.status == PluginStatus.ENABLED}

    def clear(self) -> None:
        """Clear all registered plugins."""
        self._plugins.clear()
        logger.info("Cleared plugin registry")
