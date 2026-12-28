# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Frontend configuration delivery endpoint.

Returns per-environment runtime config (backend URL, feature flags, etc.)
so the Vue frontend does not need to bundle env-specific values.

Authorization (#15745): no authentication required by design. The SPA loads
this before any session exists -- App.vue fails closed until its runtime
feature flags resolve -- so it cannot sit behind a login. It therefore
carries only what a signed-out client needs: no host inventory and no
credentials, on the success path and the fallback path alike. No endpoint
serves the fleet host list to the SPA: ``/system/frontend-config`` never
carried one, and the terminal falls back to its built-in DEFAULT_HOSTS
(whether that list is itself internal depends on the build -- #16258).
"""

from typing import Any, Dict

from fastapi import APIRouter

from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as ssot_config
from chat_workflow import limits as chat_limits
from constants.network_constants import NetworkConstants
from constants.path_constants import PathConstants
from conversation_file_quota import MAX_FILE_BYTES
from services.config_service import ConfigService

router = APIRouter()
logger = get_logger(__name__)


def _build_project_config() -> Dict[str, Any]:
    """
    Build static project configuration section.

    Issue #281: Extracted helper for project config.
    """
    return {
        "root_path": str(PathConstants.PROJECT_ROOT),
        "name": "AutoBot",
        "version": "unknown",  # the repo declares no version (#17821)
    }


def _company_os_enabled() -> bool:
    """
    Whether the Company OS (LLC) module is available in this deployment.

    The LLC company endpoints require a PostgreSQL-backed deployment, which
    AutoBot always provides (#10636).  The frontend consumes this flag to
    decide whether to surface the Company OS nav item (#10502).
    """
    try:
        from user_management.config import get_deployment_config

        return bool(get_deployment_config().postgres_enabled)
    except Exception:  # pragma: no cover - config import/availability is best-effort
        logger.warning("Could not resolve deployment config for company_os flag", exc_info=True)
        return False


def _build_features_config(source: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build features configuration section from any config source.

    Issue #281: Extracted helper for features config.

    Args:
        source: Config dict (either full_config.get("features", {}) or features section)
    """
    return {
        "chat_enabled": source.get("chat_enabled", True),
        "knowledge_base_enabled": source.get("knowledge_base_enabled", True),
        "terminal_enabled": source.get("terminal_enabled", True),
        "desktop_enabled": source.get("desktop_enabled", True),
        "system_monitoring_enabled": source.get("system_monitoring_enabled", True),
        # #10502: Company OS (LLC) requires a PostgreSQL company/multi-company
        # deployment. Surfaced so the frontend can gate the nav item + view.
        "company_os_enabled": _company_os_enabled(),
    }


def _build_ui_config(source: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build UI configuration section from any config source.

    Issue #281: Extracted helper for UI config.

    Args:
        source: Config dict (either full_config.get("ui", {}) or ui section)
    """
    return {
        "theme": source.get("theme", "light"),
        "language": source.get("language", "en"),
        "auto_scroll": source.get("auto_scroll", True),
        "notifications": source.get("notifications", True),
    }


def _build_performance_config(source: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build performance configuration section from any config source.

    Issue #281: Extracted helper for performance config.

    Args:
        source: Config dict (either full_config.get("performance", {}) or performance section)
    """
    return {
        "cache_enabled": source.get("cache_enabled", True),
        "lazy_loading": source.get("lazy_loading", True),
        "chunk_loading": source.get("chunk_loading", True),
    }


def _build_timeouts_config(source: Dict[str, Any]) -> Dict[str, int]:
    """
    Build operation-specific timeout configuration.

    Issue #598: Centralized timeout management - SINGLE SOURCE OF TRUTH.
    All timeout values are in milliseconds.

    Args:
        source: Config dict (typically full_config.get("api", {}).get("timeouts", {}))

    Returns:
        Dict with operation-specific timeout values
    """
    return {
        # Standard API operations (30 seconds)
        "default": source.get("default", 30000),
        # Knowledge base / vectorization operations (5 minutes)
        "knowledge": source.get("knowledge", 300000),
        # File upload operations (5 minutes)
        "upload": source.get("upload", 300000),
        # Health check operations (5 seconds)
        "health": source.get("health", 5000),
        # Quick operations (5 seconds)
        "short": source.get("short", 5000),
        # Long-running operations (2 minutes)
        "long": source.get("long", 120000),
        # Analytics/reporting operations (3 minutes)
        "analytics": source.get("analytics", 180000),
        # Search operations (30 seconds)
        "search": source.get("search", 30000),
    }


def _build_limits_config() -> Dict[str, int]:
    """
    The largest file the chat reads from an attachment, so the message box keeps no copy of it (#22202).

    A file the chat would not read is refused before it is uploaded; one that is too large to store is refused as well.
    """
    return {"chat_attachment_max_bytes": min(chat_limits.ATTACHMENT_MAX_FILE_BYTES, MAX_FILE_BYTES)}


def _build_fallback_config() -> Dict[str, Any]:
    """
    Build fallback frontend config when primary config fails.

    Issue #281: Extracted helper for fallback config building.

    Returns:
        Complete fallback frontend configuration dict
    """
    from config import config_manager

    backend_config = config_manager.get_backend_config()

    # Get defaults from config manager
    api_config = config_manager.get_config_section("api") or {}
    websocket_config = config_manager.get_config_section("websocket") or {}
    features_config = config_manager.get_config_section("features") or {}
    ui_config = config_manager.get_config_section("ui") or {}
    performance_config = config_manager.get_config_section("performance") or {}

    return {
        "project": _build_project_config(),
        "api": {
            "base_url": backend_config.get("host"),
            "port": backend_config.get("port"),
            "timeout": api_config.get("timeout", 30000),  # milliseconds
            "retry_attempts": api_config.get("retry_attempts", 3),
            # Issue #598: Include operation-specific timeouts
            "timeouts": _build_timeouts_config(api_config.get("timeouts", {})),
        },
        "websocket": {
            # #14822: advertise the channel socket. Telling clients to use the
            # legacy broadcast endpoint would undo the migration for anyone who
            # reads their WebSocket URL from this config rather than hard-coding it.
            "url": f"ws://{backend_config.get('host')}:{backend_config.get('port')}/api/ws/live",
            "reconnect_attempts": websocket_config.get("reconnect_attempts", 5),
            "reconnect_delay": websocket_config.get("reconnect_delay", 1000),
        },
        "features": _build_features_config(features_config),
        "ui": _build_ui_config(ui_config),
        "performance": _build_performance_config(performance_config),
        "limits": _build_limits_config(),
    }


@router.get("/frontend-config", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_frontend_config",
    error_code_prefix="FRONTEND_CONFIG",
)
async def get_frontend_config():
    """
    Get frontend-specific configuration.

    Issue #281: Refactored from 139 lines to use extracted helper methods.
    """
    try:
        # Get the full config and extract frontend-relevant settings
        full_config = ConfigService.get_full_config()

        # Extract frontend-relevant configuration using NetworkConstants methods
        # and extracted helpers (Issue #281, Issue #372)
        api_config = NetworkConstants.get_api_config()
        frontend_config = {
            "project": _build_project_config(),
            "api": {
                **api_config,
                "timeout": full_config.get("api", {}).get("timeout", 30000),  # milliseconds
                "retry_attempts": full_config.get("api", {}).get("retry_attempts", 3),
                # Issue #598: Include operation-specific timeouts
                "timeouts": _build_timeouts_config(full_config.get("api", {}).get("timeouts", {})),
            },
            "websocket": {
                "url": ssot_config.websocket_url,
                "reconnect_attempts": full_config.get("websocket", {}).get("reconnect_attempts", 5),
                "reconnect_delay": full_config.get("websocket", {}).get("reconnect_delay", 1000),
            },
            "features": _build_features_config(full_config.get("features", {})),
            "ui": _build_ui_config(full_config.get("ui", {})),
            "performance": _build_performance_config(full_config.get("performance", {})),
            "limits": _build_limits_config(),
        }

        logger.info("Frontend configuration provided successfully")
        return frontend_config

    except Exception as e:
        logger.error("Error getting frontend config: %s", str(e))
        # Return fallback config (Issue #281: uses extracted helper)
        logger.warning("Returning default frontend config due to error: %s", str(e))
        return _build_fallback_config()
