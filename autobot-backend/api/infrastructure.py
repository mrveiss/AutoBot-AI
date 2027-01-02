# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Infrastructure hosts API.

Provides user-configured infrastructure hosts (from secrets) for use
by the chat terminal and host-selection UI components.

Issue #1310: Fleet/system VMs removed — they belong in SLM only.
"""

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.schemas_system import InfrastructureHostsResponse
from api.secrets_audit import audit_secret_op
from api.secrets_delete_outcome import audited_legacy_delete
from api.user_ssh_hosts import HostViewer, host_of, host_viewer, hosts_of
from auth_middleware import check_admin_permission, get_auth_middleware
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from security.secrets_store_errors import SecretsStoreUnavailable
from services.audit.audit import audit_record

router = APIRouter(tags=["infrastructure"])

# Issue #1310: Fleet hosts removed from main UI.
# System infrastructure VMs should only appear in SLM.
# This endpoint now returns only user-configured hosts from secrets.


@router.get("/hosts", response_model=InfrastructureHostsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_infrastructure_hosts",
    error_code_prefix="INFRASTRUCTURE",
)
async def get_infrastructure_hosts(
    capability: str | None = Query(None, description="Filter by capability (ssh, vnc)"),
    chat_id: str | None = Query(
        None, description="Chat whose own hosts are listed too; counts for administrators only"
    ),
    admin_check: bool = Depends(check_admin_permission),
    viewer: HostViewer = Depends(host_viewer),
) -> Dict[str, Any]:
    """Return user-configured hosts from secrets, filtered by capability.

    Issue #1310: Fleet/system hosts removed — they belong in SLM only.
    Only hosts explicitly added by the user via Secrets are returned.
    Requires: admin permission.
    """
    # #16426: admin-only because this returns connection metadata -- host, ports,
    # username, os, capabilities -- for every host, not just the caller's own.
    #
    # Deliberately a comment and not part of the docstring: FastAPI publishes a
    # route's docstring as the OpenAPI `description`, which reaches
    # autobot-frontend/src/types/generated/api.ts and anything served from the
    # schema. An endpoint description is client-facing documentation, so it is no
    # place to narrate the access-control defect this route used to have (#16827).
    try:
        hosts = hosts_of(viewer.user, viewer.chat_id)
    except SecretsStoreUnavailable as exc:
        # #14126: a store failure is not an empty configuration.
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if capability:
        hosts = [h for h in hosts if capability in h.get("capabilities", [])]

    return {"hosts": hosts}


@router.delete("/hosts/{host_id}")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_infrastructure_host",
    error_code_prefix="INFRASTRUCTURE",
)
async def delete_infrastructure_host(
    host_id: str,
    http_request: Request,
    admin_check: bool = Depends(check_admin_permission),
    viewer: HostViewer = Depends(host_viewer),
) -> Dict[str, Any]:
    """Delete a user-configured infrastructure host.

    Issue #1310: infra hosts are user Secrets entries of type
    ``infrastructure_host``; deleting the host removes its Secrets entry.
    Mirrors the GET read-shim — the host id IS the secret id. Returns 404
    when no matching infrastructure host exists.
    Requires: admin permission.
    """
    # #16426: admin-only. The previous dependency was `get_current_user`, which
    # gated on being signed in and nothing else. See the GET route above for why
    # this rationale is a comment rather than docstring text (#16827).
    if host_of(viewer.user, host_id, viewer.chat_id) is None:
        raise HTTPException(status_code=404, detail="Infrastructure host not found")

    async def delete_entry(_owner_id: str) -> None:
        from api.secrets import get_secrets_manager

        if not await asyncio.to_thread(get_secrets_manager().delete_secret, host_id, chat_id=viewer.chat_id):
            raise HTTPException(status_code=404, detail="Infrastructure host not found")

    await audited_legacy_delete(
        host_id, http_request, delete_entry, audit=audit_secret_op, record=audit_record, auth=get_auth_middleware
    )
    return {"status": "success", "id": host_id}
