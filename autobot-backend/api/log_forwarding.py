# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Log Forwarding API

Provides endpoints to manage log forwarding destinations via the GUI.
Supports multiple destination types: Seq, Elasticsearch, Loki, Syslog (UDP/TCP/TLS), Webhook, File.

Features:
- CRUD operations for log forwarding destinations
- Health checks and connectivity tests
- Global and per-host configuration scope
- Start/stop forwarding service control
- Real-time status and statistics
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any, Callable, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query

from api.schemas_log_forwarding import (
    LogForwardingDestinationItem,
    LogFwdAutoStartResponse,
    LogFwdCreateUpdateResponse,
    LogFwdDestinationCreate,
    LogFwdDestinationTypesResponse,
    LogFwdDestinationUpdate,
    LogFwdKnownHostsResponse,
    LogFwdMessageResponse,
    LogFwdStatusResponse,
    LogFwdTestAllResponse,
    LogFwdTestResponse,
)
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.error_utils import user_facing_detail
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from services.log_forwarding import store
from services.log_forwarding.catalogue import destination_type_catalogue, syslog_protocol_catalogue
from services.log_forwarding.changes import merged_destination, new_destination
from services.log_forwarding.destination_config import DestinationConfig
from services.log_forwarding.factory import destination_refusal
from services.log_forwarding.service import LogForwarder

logger = get_logger(__name__)

router = APIRouter(tags=["log-forwarding"])

# Singleton forwarder instance, one per worker process; they share the saved settings.
_forwarder: LogForwarder | None = None
_forwarder_lock = asyncio.Lock()
_SWITCHED_OFF = ". Forwarding is switched off, as no destination is left to send to: press Start to send again"


async def _this_forwarder() -> LogForwarder:
    """This process's log forwarder; the saved settings are not looked at."""
    global _forwarder
    async with _forwarder_lock:
        if _forwarder is None:
            _forwarder = LogForwarder(service_start=await asyncio.to_thread(store.service_start_id))
    return _forwarder


async def _get_forwarder() -> LogForwarder:
    """The log forwarder, with what is saved now."""
    forwarder = await _this_forwarder()
    await forwarder.refresh()
    return forwarder


async def stop_forwarder_if_running() -> bool:
    """Stop this process's forwarding and supervisor WITHOUT constructing a forwarder if never created.

    What is queued is sent, within the send timeout. Returns True if it was forwarding. Issue #11638.
    """
    if _forwarder is None:
        return False
    was_running = _forwarder.running
    await _forwarder.close()
    return was_running


def _usable(build: Callable[[], DestinationConfig]) -> DestinationConfig:
    """What ``build`` makes, or a 400 that says why not. Reads the disk: runs in the saving thread."""
    try:
        made = build()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=user_facing_detail(exc))
    if refusal := destination_refusal(made):
        raise HTTPException(status_code=400, detail=refusal)
    return made


def _destination_to_response(dest: Any, numbers: Dict[str, Any]) -> Dict[str, Any]:
    """One destination as served, the only way: its sanitized config plus its numbers (#18734).

    The masked credentials go out as `api_key_masked` / `password_masked`: a response
    model must never name a stored credential, masked or not (#17865).
    """
    data = dest.config.to_dict_sanitized()
    data["api_key_masked"] = data.pop("api_key", None)
    data["password_masked"] = data.pop("password", None)
    return {**data, **numbers}


async def _served(forwarder: LogForwarder, name: str) -> Dict[str, Any]:
    numbers, _ = await forwarder.views()
    return _destination_to_response(forwarder.destinations[name], numbers[name])


@router.get("/destinations", response_model=List[LogForwardingDestinationItem])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_destinations",
    error_code_prefix="LOG_FORWARDING",
)
async def list_destinations(
    admin_check: bool = Depends(check_admin_permission),
) -> List[Dict[str, Any]]:
    """List all configured log forwarding destinations.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()
        numbers, _ = await forwarder.views()
        return [_destination_to_response(dest, numbers[name]) for name, dest in forwarder.destinations.items()]
    except Exception as e:
        logger.error("Error listing destinations: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/destinations/{name}", response_model=LogForwardingDestinationItem)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_destination",
    error_code_prefix="LOG_FORWARDING",
)
async def get_destination(
    name: str,
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Get a specific destination by name.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()
        if name not in forwarder.destinations:
            raise HTTPException(status_code=404, detail=f"Destination not found: {name}")

        return await _served(forwarder, name)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error getting destination %s: %s", name, e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/destinations", response_model=LogFwdCreateUpdateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_destination_endpoint",
    error_code_prefix="LOG_FORWARDING",
)
async def create_destination_endpoint(
    data: LogFwdDestinationCreate,
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Create a new log forwarding destination.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        def _new(existing: DestinationConfig | None) -> DestinationConfig:
            if existing is not None:
                raise HTTPException(status_code=409, detail=f"Destination already exists: {data.name}")
            return _usable(lambda: new_destination(data.model_dump()))

        await forwarder.save_destination(data.name, _new)

        return {
            "message": f"Destination created: {data.name}",
            "destination": await _served(forwarder, data.name),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error creating destination: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/destinations/{name}", response_model=LogFwdCreateUpdateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_destination",
    error_code_prefix="LOG_FORWARDING",
)
async def update_destination(
    name: str,
    data: LogFwdDestinationUpdate,
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Update an existing destination.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        if name not in forwarder.destinations:
            raise HTTPException(status_code=404, detail=f"Destination not found: {name}")

        update_dict = data.model_dump(exclude_unset=True)

        def _merged(existing: DestinationConfig | None) -> DestinationConfig:
            if existing is None:
                raise HTTPException(status_code=404, detail=f"Destination not found: {name}")
            return _usable(lambda: merged_destination(existing, update_dict))

        note = _SWITCHED_OFF if await forwarder.save_destination(name, _merged) else ""

        return {"message": f"Destination updated: {name}{note}", "destination": await _served(forwarder, name)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating destination %s: %s", name, e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/destinations/{name}", response_model=LogFwdMessageResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_destination",
    error_code_prefix="LOG_FORWARDING",
)
async def delete_destination(
    name: str,
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, str]:
    """Delete a log forwarding destination.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        switched_off = await forwarder.remove_destination(name)
        if switched_off is None:
            raise HTTPException(status_code=404, detail=f"Destination not found: {name}")

        return {"message": f"Destination deleted: {name}{_SWITCHED_OFF if switched_off else ''}"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error deleting destination %s: %s", name, e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/destinations/{name}/test", response_model=LogFwdTestResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="test_destination",
    error_code_prefix="LOG_FORWARDING",
)
async def test_destination(
    name: str,
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Test connectivity to a destination.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        if name not in forwarder.destinations:
            raise HTTPException(status_code=404, detail=f"Destination not found: {name}")

        dest = forwarder.destinations[name]
        healthy = (await forwarder.test_destinations(only=name))[name]

        return {
            "name": name,
            "healthy": healthy,
            "last_error": dest._last_error,
            "message": ("Connection successful" if healthy else f"Connection failed: {dest._last_error}"),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error testing destination %s: %s", name, e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/test-all", response_model=LogFwdTestAllResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="test_all_destinations",
    error_code_prefix="LOG_FORWARDING",
)
async def test_all_destinations(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Test connectivity to all destinations.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()
        results = await forwarder.test_destinations()

        return {
            "results": results,
            "total": len(results),
            "healthy": sum(1 for v in results.values() if v),
            "unhealthy": sum(1 for v in results.values() if not v),
        }
    except Exception as e:
        logger.error("Error testing all destinations: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/status", response_model=LogFwdStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_status",
    error_code_prefix="LOG_FORWARDING",
)
async def get_status(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Get log forwarding service status and statistics.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        numbers, queue_size = await forwarder.views()
        destinations = forwarder.destinations
        shown = [
            {
                **dest.stats,
                **numbers[name],
                "enabled": dest.config.enabled,
                "scope": dest.config.to_dict_sanitized()["scope"],
            }
            for name, dest in destinations.items()
        ]

        return {
            "running": await forwarder.is_forwarding(),
            "hostname": forwarder.hostname,
            "queue_size": queue_size,
            "destinations": shown,
            "total_destinations": len(destinations),
            "enabled_destinations": sum(1 for d in destinations.values() if d.config.enabled),
            "healthy_destinations": sum(1 for item in shown if item["healthy"]),
            "total_sent": sum(item["sent_count"] for item in shown),
            "total_failed": sum(item["failed_count"] for item in shown),
        }
    except Exception as e:
        logger.error("Error getting status: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/start", response_model=LogFwdMessageResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="start_forwarding",
    error_code_prefix="LOG_FORWARDING",
)
async def start_forwarding(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, str]:
    """Start the log forwarding service.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _get_forwarder()

        was_running = await forwarder.is_forwarding()
        # Saved even when running, so that it counts as later than a stop that could not be saved.
        if not await forwarder.request_start():
            return {"message": "Not started: no enabled destination has an address"}
        forwarder.supervise()
        return {"message": f"Log forwarding service {'is already running' if was_running else 'started'}"}
    except Exception as e:
        logger.error("Error starting log forwarding: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/stop", response_model=LogFwdMessageResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="stop_forwarding",
    error_code_prefix="LOG_FORWARDING",
)
async def stop_forwarding(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, str]:
    """Stop the log forwarding service.

    Issue #744: Requires admin authentication.
    """
    try:
        forwarder = await _this_forwarder()  # a stop never waits for the settings to be read

        was_running = await forwarder.is_forwarding()
        # Stops whatever the status says: a stop never depends on a question answering.
        if not await forwarder.request_stop():
            forwarder.supervise()  # which tries the save again
            return {
                "message": "The stop could not be saved. This worker sends nothing and retries; another may still "
                "send until it is saved. Check the settings file and its directory."
            }
        if not was_running:
            return {"message": "Log forwarding service is not running"}

        return {"message": "Log forwarding service stopped"}
    except Exception as e:
        logger.error("Error stopping log forwarding: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/destination-types", response_model=LogFwdDestinationTypesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_destination_types",
    error_code_prefix="LOG_FORWARDING",
)
async def get_destination_types(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Get available destination types and their configuration options.

    Issue #744: Requires admin authentication.
    Issue #1088: the static lists live in services.log_forwarding.catalogue.
    """
    return {
        "types": destination_type_catalogue(),
        "scopes": [
            {"value": "global", "label": "Global", "description": "Apply to all hosts"},
            {
                "value": "per_host",
                "label": "Per Host",
                "description": "Apply only to specified hosts",
            },
        ],
        "log_levels": ["Debug", "Information", "Warning", "Error", "Fatal"],
        "syslog_protocols": syslog_protocol_catalogue(),
    }


@router.get("/known-hosts", response_model=LogFwdKnownHostsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_known_hosts",
    error_code_prefix="LOG_FORWARDING",
)
async def get_known_hosts(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Get list of known AutoBot hosts for per-host configuration.

    Issue #744: Requires admin authentication.
    """
    # Return the known AutoBot infrastructure hosts from SSOT config
    return {
        "hosts": [
            {
                "hostname": "autobot-main",
                "ip": config.vm.main,
                "description": "Main Machine (Backend API)",
            },
            {
                "hostname": "autobot-frontend",
                "ip": config.vm.frontend,
                "description": "Frontend VM",
            },
            {
                "hostname": "autobot-npu-worker",
                "ip": config.vm.npu,
                "description": "NPU Worker VM",
            },
            {
                "hostname": "autobot-redis",
                "ip": config.vm.redis,
                "description": "Redis VM",
            },
            {
                "hostname": "autobot-ai-stack",
                "ip": config.vm.aistack,
                "description": "AI Stack VM",
            },
            {
                "hostname": "autobot-browser",
                "ip": config.vm.browser,
                "description": "Browser VM",
            },
        ],
        "current_hostname": socket.gethostname(),
    }


# Issue #553: Auto-start configuration
@router.get("/auto-start", response_model=LogFwdAutoStartResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_auto_start",
    error_code_prefix="LOG_FORWARDING",
)
async def get_auto_start(
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Get auto-start configuration.

    Issue #744: Requires admin authentication.
    """
    forwarder = await _get_forwarder()
    return {
        "auto_start": forwarder.auto_start,
        "message": ("Auto-start is enabled" if forwarder.auto_start else "Auto-start is disabled"),
    }


@router.put("/auto-start", response_model=LogFwdAutoStartResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="set_auto_start",
    error_code_prefix="LOG_FORWARDING",
)
async def set_auto_start(
    enabled: bool = Query(..., description="Enable or disable auto-start"),
    admin_check: bool = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Set auto-start configuration.

    Issue #744: Requires admin authentication.
    """
    forwarder = await _get_forwarder()
    await forwarder.set_auto_start(enabled)
    return {
        "auto_start": forwarder.auto_start,
        "message": f"Auto-start {'enabled' if enabled else 'disabled'}",
    }
