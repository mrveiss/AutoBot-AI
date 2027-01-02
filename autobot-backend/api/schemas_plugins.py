# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request and response models of the plugin routes (``api/plugins.py``, #730)."""

from typing import Dict, List

from pydantic import BaseModel, Field


class PluginConfigUpdate(BaseModel):
    """Plugin configuration update request."""

    config: Dict = Field(..., description="Plugin configuration")


class PluginListResponse(BaseModel):
    """List of plugins response."""

    plugins: List[Dict] = Field(..., description="Plugin information list")
    total: int = Field(..., description="Total plugin count")


class PluginInstallGitRequest(BaseModel):
    """Install a plugin from a Git URL."""

    url: str = Field(..., description="HTTP(S) Git repository URL")
    ref: str | None = Field(default=None, description="Branch or tag to clone (default: HEAD)")


class PluginInstallResponse(BaseModel):
    """Result of a plugin install operation."""

    name: str = Field(..., description="Installed plugin name")
    version: str = Field(..., description="Plugin version from manifest")
    path: str = Field(..., description="Filesystem path where the plugin was installed")
    source: str = Field(..., description="Install source: 'zip' or 'git'")
    message: str = Field(..., description="Human-readable status message")


class PluginEnvStatusEntry(BaseModel):
    """Per-env-var status (never contains the actual value)."""

    configured: bool
    secret: bool
    required: bool
    description: str
    docs_url: str | None = None
    obtain_steps: List[str] = []


class PluginEnvStatusResponse(BaseModel):
    """Response for GET /plugins/{plugin_name}/env-status."""

    plugin_name: str
    env_vars: Dict[str, PluginEnvStatusEntry]


class PluginCapabilitiesResponse(BaseModel):
    """Response for GET /plugins/{plugin_name}/capabilities.

    Shows required capabilities and current approval status.
    Issue #9049.
    """

    plugin_name: str
    trust_tier: str
    required_capabilities: List[str]
    granted_capabilities: List[str]
    pending_approval: List[str]


class ApproveCapabilitiesRequest(BaseModel):
    """Request to approve plugin capabilities.

    Issue #9049.
    """

    capabilities: List[str] = Field(
        ...,
        description="List of capability strings to approve (e.g. ['kb:read', 'llm:call'])",
    )
