# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM TTS worker configuration API routes (#23316).

Admin-only endpoints for the TTS worker's audio watermark switch. The setting is stored in the Setting
table, reaches every later ``tts-worker`` run through the role vars provider, and is pushed to the nodes
carrying the role by ``/apply``.
"""

from typing import Annotated, Dict, List

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.auth.permissions import Permission
from autobot_shared.logging_manager import get_logger
from models.database import Setting
from services.auth import require_permission
from services.database import get_db
from services.role_settings import (
    apply_role_config,
    refuse_secret_named_vars,
    register_role_vars_provider,
    upsert_setting,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/settings/admin/tts-worker", tags=["tts-worker-config"])

_WATERMARK_KEY = "tts_watermark_enabled"
_WATERMARK_DESC = "AudioSeal watermark on synthesized speech"
_PLAYBOOK = "playbooks/update-tts-worker-config.yml"
# The node_roles tokens ``role_tts_worker_active`` accepts (ansible/inventory/group_vars/all.yml), so Apply
# counts the nodes the playbook changes, not every node; a test pins the two together.
TTS_ROLE_TOKENS = frozenset({"tts-worker", "autobot-tts-worker"})


class TtsWorkerConfig(BaseModel):
    """TTS worker settings an admin can change."""

    watermark_enabled: bool = False


class TtsWorkerConfigResponse(BaseModel):
    """Response for GET and PUT."""

    config: TtsWorkerConfig
    message: str | None = None


class TtsWorkerApplyRequest(BaseModel):
    """Which nodes to push to; none means every node carrying the role."""

    node_ids: List[str] | None = None


class TtsWorkerApplyResponse(BaseModel):
    """Result of an Apply run."""

    success: bool
    message: str
    node_count: int
    output: str | None = None


def _role_vars(config: TtsWorkerConfig) -> Dict[str, str]:
    """The ``tts-worker`` role's vars for ``config``; the one place the setting becomes an Ansible var."""
    return {_WATERMARK_KEY: "true" if config.watermark_enabled else "false"}


async def _stored_row(db: AsyncSession):
    """The stored watermark ``Setting`` row, or ``None`` (one query)."""
    result = await db.execute(select(Setting).where(Setting.key == _WATERMARK_KEY))
    return result.scalar_one_or_none()


def _config_of(row) -> TtsWorkerConfig:
    """The config a stored row describes; an unsaved switch is off."""
    return TtsWorkerConfig(watermark_enabled=bool(row) and str(row.value).lower() == "true")


async def _load_config(db: AsyncSession) -> TtsWorkerConfig:
    """The stored config."""
    return _config_of(await _stored_row(db))


async def _stored_role_vars(db: AsyncSession) -> Dict[str, str]:
    """Stored vars for every ``tts-worker`` run (#23461); nothing saved yet means the role default."""
    row = await _stored_row(db)
    return _role_vars(_config_of(row)) if row else {}


register_role_vars_provider("tts-worker", _stored_role_vars, [_WATERMARK_KEY])


@router.get("", response_model=TtsWorkerConfigResponse)
async def get_tts_worker_config(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_READ))],
) -> TtsWorkerConfigResponse:
    """Get the TTS worker configuration (admin only)."""
    return TtsWorkerConfigResponse(config=await _load_config(db))


@router.put("", response_model=TtsWorkerConfigResponse)
async def save_tts_worker_config(
    config: TtsWorkerConfig,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> TtsWorkerConfigResponse:
    """Save the TTS worker configuration (admin only); Apply pushes it to the nodes."""
    values = _role_vars(config)
    refuse_secret_named_vars("tts-worker", values)
    await upsert_setting(db, _WATERMARK_KEY, values[_WATERMARK_KEY], _WATERMARK_DESC)
    await db.commit()
    logger.info("TTS worker config saved: watermark_enabled=%s", config.watermark_enabled)
    return TtsWorkerConfigResponse(config=await _load_config(db), message="Configuration saved")


@router.post("/apply", response_model=TtsWorkerApplyResponse)
async def apply_tts_worker_config(
    request: TtsWorkerApplyRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> TtsWorkerApplyResponse:
    """Push the TTS worker configuration to its nodes via Ansible (admin only)."""
    extra_vars = _role_vars(await _load_config(db))
    result = await apply_role_config(db, _PLAYBOOK, ["tts-worker"], extra_vars, request.node_ids, TTS_ROLE_TOKENS)
    return TtsWorkerApplyResponse(**result)
