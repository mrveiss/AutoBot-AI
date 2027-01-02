# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Code sync status, refresh and node sync response models (Issue #741), split out of schemas.py."""

from datetime import datetime

from pydantic import BaseModel, Field


class CodeSyncStatusResponse(BaseModel):
    """``GET /code-sync/status``: fleet drift against the code source, plus that tree's release and notes (#23171)."""

    latest_version: str | None = None
    local_version: str | None = None
    # #23171: release of the code source tree (None = no release tag at its HEAD) and that
    # release's changelog section; both None when unreleased, never a placeholder.
    release_version: str | None = None
    release_notes: str | None = None
    last_fetch: datetime | None = None
    has_update: bool = False
    outdated_nodes: int = 0
    total_nodes: int = 0
    # #11820: components deployed on this box whose files drift from code_source.
    # Non-empty: stale even if node code_version matches latest, so never report "up to date".
    stale_components: list[str] = []
    stale_scan_unknown: bool = False  # #20250: the scan gave no answer, so stale_components proves nothing
    # #15323: per-component "stale"/"healthy"/"unknown" — does the RUNNING
    # service's loaded code match what stale_components already knows is on
    # disk? Distinct question: a component can have zero file drift and still
    # be stale here if a post-sync failure rewrote its tree without a restart
    # landing. "unknown" (never "healthy") when either side is undeterminable.
    process_divergence: dict[str, str] = {}
    # #12776: post-hoc verdict on the last self-update run. The self-update path
    # restarts this backend mid-run by design, so the process that launched the
    # playbook is gone before it finishes — completion can only be judged from
    # the log afterwards. Without this, a run that died after Play 1 still
    # reported a successful update (#12596, invisible across two fix attempts).
    self_update_incomplete: bool = False
    self_update_detail: str | None = None


class CodeSyncRefreshResponse(BaseModel):
    """Response after manual refresh."""

    success: bool
    message: str
    latest_version: str | None = None
    has_update: bool = False


class NodeSyncResponse(BaseModel):
    """Response from node sync operation."""

    success: bool
    message: str
    node_id: str
    job_id: str | None = None
    # #23756: steps of the run that failed without failing it, redacted.
    warnings: list[str] = Field(default_factory=list)


class MarkSyncedRequest(BaseModel):
    """Request to mark a node as synced without running rsync."""

    version: str | None = None  # commit hash; defaults to slm_agent_latest_commit


class MarkSyncedResponse(BaseModel):
    """Response for mark-synced endpoint."""

    success: bool
    node_id: str
    version: str
