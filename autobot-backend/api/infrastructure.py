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

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query

from api.schemas_system import InfrastructureHostsResponse
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT
from security.secrets_store_errors import SecretsStoreUnavailable

logger = get_logger(__name__)
router = APIRouter(tags=["infrastructure"])

# Issue #1310: Fleet hosts removed from main UI.
# System infrastructure VMs should only appear in SLM.
# This endpoint now returns only user-configured hosts from secrets.


def _load_secrets_hosts() -> List[Dict[str, Any]]:
    """Load infrastructure_host secrets and convert to host dicts."""
    try:
        from api.secrets import get_secrets_manager

        secrets = get_secrets_manager().list_secrets()
        hosts = []
        for s in secrets:
            if s.get("type") != "infrastructure_host":
                continue
            meta = s.get("metadata") or {}
            hosts.append(
                {
                    "id": s["id"],
                    "name": s.get("name", ""),
                    "host": meta.get("host", ""),
                    "ssh_port": meta.get("ssh_port", DEFAULT_SSH_PORT),
                    "vnc_port": meta.get("vnc_port"),
                    "username": meta.get("username") or "",
                    "os": meta.get("os"),
                    "description": s.get("description", ""),
                    "capabilities": meta.get("capabilities") or [],
                }
            )
        return hosts
    except Exception as exc:
        # #14126: returning [] here is indistinguishable from "the user has
        # configured no hosts", so a broken or unreachable secrets store
        # rendered as an empty, healthy-looking list. The operator saw nothing
        # wrong and no host to connect to.
        logger.error("Failed to load infrastructure host secrets: %s", describe_failure(exc))
        raise SecretsStoreUnavailable("infrastructure host secrets") from exc


def get_secrets_host(host_id: str) -> Dict[str, Any] | None:
    """The one resolver for a /secrets host id (terminal_ssh and the chat Desktop share it).

    Only ``infrastructure_host`` entries resolve; any other id (a fleet node, a
    stale id) is None. Raises SecretsStoreUnavailable when the store is unreadable.
    """
    return next((h for h in _load_secrets_hosts() if h.get("id") == host_id), None)


@router.get("/hosts", response_model=InfrastructureHostsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_infrastructure_hosts",
    error_code_prefix="INFRASTRUCTURE",
)
async def get_infrastructure_hosts(
    capability: str | None = Query(None, description="Filter by capability (ssh, vnc)"),
    chat_id: str | None = Query(None, description="Associated chat session (unused, for context)"),
    admin_check: bool = Depends(check_admin_permission),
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
        hosts = _load_secrets_hosts()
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
    admin_check: bool = Depends(check_admin_permission),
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
    if not any(h["id"] == host_id for h in _load_secrets_hosts()):
        raise HTTPException(status_code=404, detail="Infrastructure host not found")

    from api.secrets import get_secrets_manager

    if not get_secrets_manager().delete_secret(host_id):
        raise HTTPException(status_code=404, detail="Infrastructure host not found")

    return {"status": "success", "id": host_id}
