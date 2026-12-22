# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Blue-green deployment request and response models (Issue #726 Phase 3), split out of schemas.py (#23540)."""

from datetime import datetime
from typing import List

from pydantic import BaseModel, Field

from blue_green_defaults import (  # top-level: see models/database.py (#16019, #23540)
    DEFAULT_HEALTH_CHECK_INTERVAL,
    DEFAULT_HEALTH_CHECK_TIMEOUT,
    DEFAULT_HEALTH_FAILURE_THRESHOLD,
    DEFAULT_POST_DEPLOY_MONITOR_DURATION,
)


class BlueGreenCreate(BaseModel):
    """Blue-green deployment creation request."""

    blue_node_id: str = Field(..., description="Source node (current production)")
    green_node_id: str = Field(..., description="Target node (will receive roles)")
    roles: List[str] = Field(..., description="Roles to migrate from blue to green")
    deployment_type: str = Field(default="upgrade", description="upgrade, migration, or failover")
    health_check_url: str | None = None
    health_check_interval: int = Field(default=DEFAULT_HEALTH_CHECK_INTERVAL, ge=5, le=60)
    health_check_timeout: int = Field(default=DEFAULT_HEALTH_CHECK_TIMEOUT, ge=60, le=1800)
    auto_rollback: bool = True
    purge_on_complete: bool = True
    # Post-deployment health monitoring (Issue #726 Phase 3)
    post_deploy_monitor_duration: int = Field(
        default=DEFAULT_POST_DEPLOY_MONITOR_DURATION,
        ge=0,
        le=7200,
        description="Seconds to monitor after deployment (0=disabled)",
    )
    health_failure_threshold: int = Field(
        default=DEFAULT_HEALTH_FAILURE_THRESHOLD,
        ge=1,
        le=10,
        description="Consecutive health failures before rollback",
    )


class BlueGreenResponse(BaseModel):
    """Blue-green deployment response."""

    id: int
    bg_deployment_id: str
    blue_node_id: str
    blue_roles: List[str]
    green_node_id: str
    green_original_roles: List[str]
    borrowed_roles: List[str]
    purge_on_complete: bool
    deployment_type: str
    health_check_url: str | None = None
    health_check_interval: int
    health_check_timeout: int
    auto_rollback: bool
    # Post-deployment health monitoring (Issue #726 Phase 3)
    post_deploy_monitor_duration: int
    health_failure_threshold: int
    health_failures: int = 0
    monitoring_started_at: datetime | None = None
    # Status tracking
    status: str
    progress_percent: int
    current_step: str | None = None
    error: str | None = None
    started_at: datetime | None = None
    switched_at: datetime | None = None
    completed_at: datetime | None = None
    rollback_at: datetime | None = None
    triggered_by: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BlueGreenListResponse(BaseModel):
    """Paginated blue-green deployment list."""

    deployments: List[BlueGreenResponse]
    total: int
    page: int
    per_page: int


class BlueGreenActionResponse(BaseModel):
    """Outcome of a switch, rollback, cancel, retry or stop-monitoring action, and the status it left."""

    action: str
    bg_deployment_id: str
    success: bool
    message: str
    status: str | None = None


class RoleBorrowRequest(BaseModel):
    """Request to borrow roles temporarily."""

    source_node_id: str
    target_node_id: str
    roles: List[str]
    duration_minutes: int = Field(default=60, ge=5, le=1440)


class RoleBorrowResponse(BaseModel):
    """Role borrowing response."""

    success: bool
    message: str
    borrowed_roles: List[str]
    source_node_id: str
    target_node_id: str
    expires_at: datetime | None = None


class RolePurgeRequest(BaseModel):
    """Request to purge roles from a node."""

    node_id: str
    roles: List[str]
    force: bool = False  # Force purge even if services are running


class RolePurgeResponse(BaseModel):
    """Which roles were purged from the node and which services had to stop for it."""

    success: bool
    message: str
    purged_roles: List[str]
    node_id: str
    services_stopped: List[str] = Field(default_factory=list)


class EligibleNodeResponse(BaseModel):
    """Node eligible for role borrowing."""

    node_id: str
    hostname: str
    ip_address: str
    current_roles: List[str]
    available_capacity: float  # 0-100, based on CPU/memory headroom
    status: str


class EligibleNodesResponse(BaseModel):
    """List of nodes eligible for role borrowing."""

    nodes: List[EligibleNodeResponse]
    total: int
