# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SSO Schemas

Pydantic models for SSO-related API requests and responses.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SSOProviderCreate(BaseModel):
    """Request model for creating an SSO provider."""

    provider_type: str = Field(..., description="SSO provider type")
    name: str = Field(..., min_length=1, max_length=255, description="Provider name")
    config: dict[str, Any] = Field(..., description="Provider configuration")
    org_id: uuid.UUID | None = Field(None, description="Organization ID (null for global)")
    is_active: bool = Field(True, description="Whether provider is active")
    is_social: bool = Field(False, description="Whether this is a social login provider")
    allow_user_creation: bool = Field(True, description="Allow JIT user provisioning")
    default_role: str = Field("user", description="Default role for new users")
    group_mapping: dict[str, str] = Field(default_factory=dict, description="Group to role mapping")


class SSOProviderUpdate(BaseModel):
    """Request model for updating an SSO provider."""

    name: str | None = Field(None, min_length=1, max_length=255)
    config: dict[str, Any] | None = None
    org_id: uuid.UUID | None = None
    is_active: bool | None = None
    is_social: bool | None = None
    allow_user_creation: bool | None = None
    default_role: str | None = None
    group_mapping: dict[str, str] | None = None


class SSOProviderResponse(BaseModel):
    """Response model for an SSO provider (excludes sensitive config)."""

    id: uuid.UUID
    org_id: uuid.UUID | None
    provider_type: str
    name: str
    is_active: bool
    is_social: bool
    allow_user_creation: bool
    default_role: str | None
    group_mapping: dict[str, str]
    last_sync_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SSOProviderListResponse(BaseModel):
    """Response model for paginated SSO provider list."""

    providers: list[SSOProviderResponse]
    total: int


class ActiveProviderResponse(BaseModel):
    """One entry of the login page's active-provider list."""

    id: str
    name: str
    provider_type: str
    is_social: bool


class SSOLoginInitResponse(BaseModel):
    """Response model for initiating SSO login."""

    provider_id: uuid.UUID
    provider_type: str
    provider_name: str
    redirect_url: str
    state: str | None = None


class LDAPLoginRequest(BaseModel):
    """Request model for LDAP login."""

    username: str = Field(..., min_length=1, description="LDAP username")
    password: str = Field(..., min_length=1, description="LDAP password")
    provider_id: uuid.UUID = Field(..., description="LDAP provider ID")


class SSOTestResponse(BaseModel):
    """Response model for SSO provider connection test."""

    success: bool
    message: str
    details: dict[str, Any] | None = None


class SSOProviderHealthResponse(BaseModel):
    """Response model for a single provider's health summary."""

    provider_id: uuid.UUID
    name: str
    success_count: int
    failure_count: int
    last_success_at: datetime | None
    health_status: str  # healthy | warning | error | unknown
    secret_staleness: dict[str, Any] | None = None  # from sso_rotation.check_staleness (#10154)

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Rotation schemas (#10154)
# ---------------------------------------------------------------------------


class SSORotateKEKRequest(BaseModel):
    """Request body for KEK rotation (rewrap DEKs, plaintext unchanged)."""

    field: str = Field(..., description="Secret field name, e.g. 'client_secret' or 'bind_password'")
    new_root_key: str = Field(..., description="URL-safe base64-encoded new root key (32 bytes decoded)")


class SSORotateValueRequest(BaseModel):
    """Request body for value rotation (new secret supplied by operator)."""

    field: str = Field(..., description="Secret field name, e.g. 'client_secret' or 'bind_password'")
    new_value: str = Field(..., min_length=1, description="New secret value from the IdP")


class SSORotationResponse(BaseModel):
    """Response from a rotation operation."""

    provider_id: uuid.UUID
    field: str
    action: str  # rotate_kek | rotate_value
    vault_id: str
    rotated_at: str


class SSOResealProposalResponse(BaseModel):
    """The open approval for the provider config re-seal, and whether this call created it (#20744)."""

    approval_id: str
    status: str
    created: bool


class SSOResealRunRequest(BaseModel):
    """The approval a human gave for the re-seal."""

    approval_id: uuid.UUID


class SSOResealResponse(BaseModel):
    """What the re-seal did; ``failed`` holds provider ids and field names, never values.

    ``unrecorded`` counts results the audit could not record.
    """

    resealed: int
    unchanged: int
    unrecorded: int
    failed: list[str]
