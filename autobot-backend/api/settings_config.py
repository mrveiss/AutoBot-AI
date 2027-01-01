# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Core application-config routes: read and write the system config (#16278).

Split out of ``api/settings.py``, which sits at its frozen file-size ceiling,
so these routes could gain a gate without growing that file (the
``password_change.py`` precedent, #15743). ``settings.py`` includes this
router, so every path is unchanged: ``/api/settings/``, ``/settings``,
``/backend``, ``/config`` and ``/clear-cache``.

Every route here is admin-only (#16278). They used to carry no auth at all,
and ``/api/settings`` is in service-auth's ``EXEMPT_PATHS``, so nothing
covered them: an anonymous caller could read the full merged config and write
it, and each write was recorded as ``created_by="admin"``. The gate is a
declared dependency rather than a call in the handler body, so
``api/settings_route_posture_test.py`` can see it (#15737).

Reads return the config with every credential masked (``redact_nested``, #18207) and its
version as an ``ETag``. A write treats a masked placeholder as "unchanged" (the stored
credential is kept) and, when it carries ``If-Match``, is refused with 409 if the config
changed since that read (#18493).
"""

from functools import partial
from typing import Any, Callable, Dict, Iterable, List

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_system import ClearCacheResponse
from api.settings_env_copies import router as env_copies_router
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, PassThroughError, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_principal_id
from autobot_shared.secret_redaction import redact_nested
from autobot_shared.settings_version import (
    ETAG_HEADER,
    StaleSettingsVersion,
    compute_settings_version,
    expected_version,
    format_etag,
    stale_conflict,
)
from config.config_removal import KeyPath, parse_key_paths, state_after_save
from services.config_merge import full_view
from services.config_revision_service import ConfigRevisionService
from services.config_service import ConfigService
from utils.catalog_http_exceptions import raise_server_error

router = APIRouter()
router.include_router(env_copies_router)  # #23716: its own module, admin-gated there

logger = get_logger(__name__)


async def require_settings_admin(request: Request, _: bool = Depends(check_admin_permission)) -> str:
    """Admin gate for every route here; returns who a config revision records.

    ``check_admin_permission`` refuses anonymous (401) and non-admin (403)
    callers before this body runs, and since #16333 the internal service key is
    not an admin, so what reaches it is always an admin session. The revision
    names that admin, even when the SLM proxy sent the key beside the session.
    A session without a username is recorded by its next identity claim, and one
    with no claim at all is a 401: never as the internal service (#16293, #16468).
    """
    user = await get_current_user(request)
    return user.get("username") or require_principal_id(user)


def _masked_read(data: Any, response: Response) -> Any:
    """The config as a client may see it, with the version of the real config as ``ETag`` (#18207, #18493)."""
    response.headers[ETAG_HEADER] = format_etag(compute_settings_version(data))
    return redact_nested(data)


def _guarded_save(
    request: Request, entity_id: str, read: Callable[[], Any], save: Callable[..., Dict[str, str]], data: dict
) -> tuple:
    """Run the save; returns ``(before_config, result)``. A stale ``If-Match`` is a 409 (#18493)."""
    try:
        before_config = read()
        # masks are restored inside the save, under the lock, against a fresh view (#23716)
        result = save(data, expected_version=expected_version(request))
    except StaleSettingsVersion as exc:
        raise stale_conflict(exc) from exc
    except PassThroughError:
        raise  # a refused config write says which file (#23738)
    except Exception as e:
        logger.error("Error saving %s config: %s", entity_id, str(e))
        raise_server_error("API_0003", f"Error saving {entity_id} config")
    return before_config, result


async def _save_with_revision(
    request: Request,
    response: Response,
    session: AsyncSession,
    actor: str,
    *,
    entity_id: str,
    read: Callable[[], Any],
    save: Callable[..., Dict[str, str]],
    data: dict,
    remove: Iterable[KeyPath] = (),
    recorded: Callable[[], Any] | None = None,
) -> Dict[str, str]:
    """Save ``data`` and record the audit revision (#1747).

    A masked placeholder in ``data`` keeps the stored value (#18207); a stale ``If-Match`` is a 409 that
    changes nothing (#18493). ``recorded`` reads what the revision compares with, where ``read`` leaves keys out.
    """
    recorded_before = recorded() if recorded else None
    before_config, result = _guarded_save(request, entity_id, read, save, data)
    response.headers[ETAG_HEADER] = format_etag(compute_settings_version(read()))  # the next write's If-Match
    before_config = before_config if recorded_before is None else recorded_before
    await ConfigRevisionService(session).create_revision(
        entity_type="system",
        entity_id=entity_id,
        before_config=before_config,
        after_config=state_after_save(before_config, data, remove),
        source="api",
        created_by=actor,
    )
    return result


def _read_config() -> Any:
    try:
        return ConfigService.get_full_config()
    except Exception as e:
        logger.error("Error getting settings: %s", str(e))
        raise_server_error("API_0003", "Error getting settings")


@router.get("/", response_model=dict, dependencies=[Depends(require_settings_admin)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_settings",
    error_code_prefix="SETTINGS",
)
async def get_settings(response: Response):
    """Get application settings - now uses full config from config.yaml"""
    return _masked_read(_read_config(), response)


@router.get("/settings", response_model=dict, dependencies=[Depends(require_settings_admin)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_settings_explicit",
    error_code_prefix="SETTINGS",
)
async def get_settings_explicit(response: Response):
    """Get application settings.

    Issue #3334: Deprecated duplicate — use GET /api/settings/ instead.
    This endpoint remains for backward compatibility but will be removed in a
    future release.
    """
    logger.warning("Deprecated endpoint called: GET /api/settings/settings. " "Use GET /api/settings/ instead. (#3334)")
    return _masked_read(_read_config(), response)


@router.post("/", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="save_settings",
    error_code_prefix="SETTINGS",
)
async def save_settings(
    request: Request,
    response: Response,
    settings_data: dict,
    session: AsyncSession = Depends(get_db_session),
    actor: str = Depends(require_settings_admin),
):
    """Save application settings (#1747: records audit revision)."""
    if not settings_data:
        logger.warning("Received empty settings data, skipping save")
        return {"status": "skipped", "message": "No data to save"}
    return await _save_with_revision(
        request,
        response,
        session,
        actor,
        entity_id="settings",
        read=ConfigService.get_full_config,
        save=ConfigService.save_full_config,
        data=settings_data,
    )


@router.post("/settings", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="save_settings_explicit",
    error_code_prefix="SETTINGS",
)
async def save_settings_explicit(
    request: Request,
    response: Response,
    settings_data: dict,
    session: AsyncSession = Depends(get_db_session),
    actor: str = Depends(require_settings_admin),
):
    """Save application settings.

    Issue #3334: Deprecated duplicate — use POST /api/settings/ instead.
    This endpoint remains for backward compatibility but will be removed in a
    future release.
    """
    logger.warning(
        "Deprecated endpoint called: POST /api/settings/settings. " "Use POST /api/settings/ instead. (#3334)"
    )
    return await save_settings(request, response, settings_data, session, actor)


@router.get("/backend", response_model=dict, dependencies=[Depends(require_settings_admin)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_backend_settings",
    error_code_prefix="SETTINGS",
)
async def get_backend_settings(response: Response):
    """Get backend-specific settings"""
    try:
        return _masked_read(ConfigService.get_backend_settings(), response)
    except Exception as e:
        logger.error("Error getting backend settings: %s", str(e))
        raise_server_error("API_0003", "Error getting backend settings")


@router.post("/backend", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="save_backend_settings",
    error_code_prefix="SETTINGS",
)
async def save_backend_settings(
    request: Request,
    response: Response,
    backend_settings: dict,
    session: AsyncSession = Depends(get_db_session),
    actor: str = Depends(require_settings_admin),
    remove: List[str] = Query(default_factory=list, description="Dotted key paths to remove from the section"),
):
    """Merge into the backend settings (#1747: audit trail).

    A key the body leaves out stays; ``remove`` names the keys to remove, and a stored credential is refused (#23908).
    """
    paths = parse_key_paths(remove)
    save = (
        partial(ConfigService.update_backend_settings, remove=paths) if paths else ConfigService.update_backend_settings
    )
    return await _save_with_revision(
        request,
        response,
        session,
        actor,
        entity_id="backend",
        read=ConfigService.get_backend_settings,
        save=save,
        data=backend_settings,
        remove=paths,
    )


@router.get("/config", response_model=dict, dependencies=[Depends(require_settings_admin)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_full_config",
    error_code_prefix="SETTINGS",
)
async def get_full_config(response: Response):
    """Get complete application configuration"""
    return _masked_read(_read_config(), response)


@router.post("/config", response_model=dict)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="save_full_config",
    error_code_prefix="SETTINGS",
)
async def save_full_config(
    request: Request,
    response: Response,
    config_data: dict,
    session: AsyncSession = Depends(get_db_session),
    actor: str = Depends(require_settings_admin),
    remove: List[str] = Query(default_factory=list, description="Dotted key paths to remove from the config"),
):
    """Merge into the stored configuration (#1747: audit trail).

    A key the body leaves out stays; ``remove`` names the keys to remove, and a stored credential is refused (#23146).
    """
    paths = parse_key_paths(remove)
    return await _save_with_revision(
        request,
        response,
        session,
        actor,
        entity_id="config",
        read=ConfigService.get_full_config,
        save=partial(ConfigService.save_full_config, remove=paths) if paths else ConfigService.save_full_config,
        data=config_data,
        remove=paths,
        recorded=partial(full_view, ConfigService) if paths else None,  # a removed key may be one no page shows
    )


@router.post("/clear-cache", response_model=ClearCacheResponse, dependencies=[Depends(require_settings_admin)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="clear_cache",
    error_code_prefix="SETTINGS",
)
async def clear_cache():
    """Clear application cache - includes config cache"""
    try:
        logger.info("Settings clear-cache endpoint called - clearing config cache")

        # Clear the ConfigService cache to force reload of settings
        ConfigService.clear_cache()

        return {
            "status": "success",
            "message": ("Configuration cache cleared. Settings will be reloaded on next request."),
            "available_endpoints": {
                "clear_all_redis": "/api/cache/redis/clear/all",
                "clear_specific_redis": "/api/cache/redis/clear/{database_name}",
                "clear_cache_type": "/api/cache/clear/{cache_type}",
            },
        }
    except Exception as e:
        logger.error("Error in clear-cache endpoint: %s", str(e))
        raise_server_error("API_0003", "Error clearing cache")
