# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Settings API Routes
"""

import json
import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api.security import create_audit_log
from autobot_shared.auth.permissions import Permission
from autobot_shared.settings_version import compute_settings_version, publish_version, require_current_row_version
from models.database import Node, Setting
from models.schemas import SettingResponse, SettingUpdate
from services.auth import get_current_user, require_permission
from services.database import get_db
from services.playbook_executor import get_playbook_executor

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])

#: Settings whose every change leaves an audit row (#20465). They steer which chat tool calls
#: ask for approval, so who changed them and from what to what must outlive the log line. The
#: values are category names and a flag, never a secret; other keys are deliberately not audited
#: here because the generic table also holds credential-adjacent values.
AUDITED_SETTING_KEYS = frozenset({"chat.relaxed_approval_categories", "chat.auto_approve_attachment_turns"})

DEFAULT_NTP_SERVERS = [
    "0.pool.ntp.org",
    "1.pool.ntp.org",
    "2.pool.ntp.org",
    "3.pool.ntp.org",
]


class TimeConfig(BaseModel):
    """Time synchronization configuration."""

    timezone: str = "UTC"
    ntp_servers: List[str] = DEFAULT_NTP_SERVERS


class TimeSyncRequest(BaseModel):
    """Request to trigger time sync on fleet nodes."""

    node_ids: List[str] | None = None  # None = all nodes


class TimeSyncResult(BaseModel):
    """Result of a time sync operation."""

    success: bool
    message: str
    node_count: int
    output: str | None = None


async def _audit_setting_change(
    db: AsyncSession, key: str, action: str, user: dict, old: str | None, new: str | None
) -> None:
    """Add the audit row for a change to an audited key to the caller's transaction (#20465).

    Written before the caller commits: if the audit row cannot be written the change is not
    stored either (fail closed), and the two land or roll back together.
    """
    if key not in AUDITED_SETTING_KEYS:
        return
    actor = str(user.get("sub", ""))
    await create_audit_log(
        db,
        category="configuration",
        action=action,
        user_id=actor,
        username=actor,
        resource_type="setting",
        resource_id=key,
        description=f"Setting {key}: {action}",
        success=True,
        extra_data={"key": key, "old_value": old, "new_value": new},
    )


def _setting_version(setting: Setting) -> str:
    """The version token of one setting row: a hash of everything a write can change (#18493)."""
    return compute_settings_version({"key": setting.key, "value": setting.value, "description": setting.description})


def _apply_setting_update(setting: Setting, setting_data: SettingUpdate) -> str | None:
    """Apply an update to the row in place; returns the value it replaced."""
    old_value = setting.value
    setting.value = setting_data.value
    if setting_data.description is not None:
        setting.description = setting_data.description
    return old_value


@router.get("/time/config", response_model=TimeConfig)
async def get_time_config(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> TimeConfig:
    """Get NTP and timezone configuration."""
    result = await db.execute(select(Setting).where(Setting.key.in_(["time_timezone", "time_ntp_servers"])))
    rows = {s.key: s.value for s in result.scalars().all()}

    ntp_raw = rows.get("time_ntp_servers")
    ntp_servers = json.loads(ntp_raw) if ntp_raw else DEFAULT_NTP_SERVERS

    return TimeConfig(
        timezone=rows.get("time_timezone", "UTC"),
        ntp_servers=ntp_servers,
    )


async def _upsert_setting(db: AsyncSession, key: str, value: str, desc: str) -> None:
    """Insert or update a setting row.

    Helper for put_time_config (Issue #955).
    """
    result = await db.execute(select(Setting).where(Setting.key == key))
    row = result.scalar_one_or_none()
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value, description=desc))


@router.put("/time/config", response_model=TimeConfig)
async def put_time_config(
    config: TimeConfig,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> TimeConfig:
    """Save NTP and timezone configuration (admin only)."""
    await _upsert_setting(db, "time_timezone", config.timezone, "Default system timezone")
    await _upsert_setting(
        db,
        "time_ntp_servers",
        json.dumps(config.ntp_servers),
        "NTP server list (JSON array)",
    )
    await db.commit()
    logger.info("Time config updated")  # #20485: names what changed, never the values
    return config


@router.post("/time/sync", response_model=TimeSyncResult)
async def sync_time(
    request: TimeSyncRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> TimeSyncResult:
    """Trigger Ansible time_sync role on fleet nodes (admin only)."""
    # Load current time config
    result = await db.execute(select(Setting).where(Setting.key.in_(["time_timezone", "time_ntp_servers"])))
    rows = {s.key: s.value for s in result.scalars().all()}
    timezone = rows.get("time_timezone", "UTC")
    ntp_raw = rows.get("time_ntp_servers")
    ntp_servers = json.loads(ntp_raw) if ntp_raw else DEFAULT_NTP_SERVERS

    # Resolve target nodes for --limit
    limit: List[str] | None = None
    node_count = 0
    if request.node_ids:
        node_result = await db.execute(select(Node).where(Node.node_id.in_(request.node_ids)))
        nodes = node_result.scalars().all()
        limit = [n.node_id for n in nodes]
        node_count = len(limit)
    else:
        node_result = await db.execute(select(Node))
        node_count = len(node_result.scalars().all())

    # Pass NTP servers as comma-separated string to avoid JSON shell-escaping issues.
    # The playbook splits on ',' to reconstruct the list.
    extra_vars = {
        "time_sync_timezone": timezone,
        "time_sync_ntp_servers_csv": ",".join(ntp_servers),
    }

    try:
        executor = get_playbook_executor()
        play_result = await executor.execute_playbook(
            playbook_name="playbooks/sync-time.yml",
            limit=limit,
            tags=["time_sync"],
            extra_vars=extra_vars,
        )
        logger.info(
            "Time sync complete: nodes=%d success=%s",
            node_count,
            play_result.get("success"),
        )
        return TimeSyncResult(
            success=play_result.get("success", False),
            message=play_result.get("message", "Sync complete"),
            node_count=node_count,
            output=play_result.get("output"),
        )
    except Exception as exc:
        logger.error("Time sync failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("", response_model=List[SettingResponse])
async def list_settings(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> List[SettingResponse]:
    """List all settings."""
    result = await db.execute(select(Setting).order_by(Setting.key))
    settings = result.scalars().all()
    return [SettingResponse.model_validate(s) for s in settings]


@router.get("/{key}", response_model=SettingResponse)
async def get_setting(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    response: Response,
) -> SettingResponse:
    """Get a setting by key; its version is the ``ETag`` (#18493)."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Setting not found",
        )

    publish_version(response, _setting_version(setting))
    return SettingResponse.model_validate(setting)


@router.put("/{key}", response_model=SettingResponse)
async def update_setting(
    key: str,
    setting_data: SettingUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
    request: Request,
    response: Response,
) -> SettingResponse:
    """Update a setting (admin only); a stale ``If-Match`` is a 409 that changes nothing (#18493)."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Setting not found",
        )

    await require_current_row_version(db, setting, request, _setting_version)
    old_value = _apply_setting_update(setting, setting_data)

    await _audit_setting_change(db, key, "setting.update", user, old_value, setting_data.value)
    await db.commit()
    await db.refresh(setting)

    logger.info("Setting updated: %s", key)
    publish_version(response, _setting_version(setting))
    return SettingResponse.model_validate(setting)


@router.post("/{key}", response_model=SettingResponse, status_code=status.HTTP_201_CREATED)
async def create_setting(
    key: str,
    setting_data: SettingUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
    response: Response,
) -> SettingResponse:
    """Create a new setting (admin only); its version is the ``ETag`` (#18493)."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Setting already exists",
        )

    setting = Setting(
        key=key,
        value=setting_data.value,
        description=setting_data.description,
    )
    db.add(setting)
    await _audit_setting_change(db, key, "setting.create", user, None, setting_data.value)
    await db.commit()
    await db.refresh(setting)

    logger.info("Setting created: %s", key)
    publish_version(response, _setting_version(setting))
    return SettingResponse.model_validate(setting)


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_setting(
    key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> None:
    """Delete a setting (admin only)."""
    protected_keys = {
        "initialized",
        "monitoring_location",
        "prometheus_url",
        "grafana_url",
        "auto_remediate",
        "auto_restart_services",
        "auto_rollback",
        "heartbeat_timeout",
        "rollback_window_seconds",
    }

    if key in protected_keys:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete protected setting",
        )

    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Setting not found",
        )

    await _audit_setting_change(db, key, "setting.delete", user, setting.value, None)
    await db.delete(setting)
    await db.commit()

    logger.info("Setting deleted: %s", key)
