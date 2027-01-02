# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Onboarding API (Issue #5061)

Provides first-run UX endpoints:
  GET  /api/onboarding/presets  — curated starter preset catalogue (auth required)
  GET  /api/onboarding/doctor   — hardware + service health report  (auth required)
  POST /api/onboarding/apply    — atomically apply a preset         (admin required)
  GET  /api/onboarding/status   — bootstrap probe — INTENTIONALLY unauthenticated
                                  (frontend router guard calls before login; see #6568)
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException

from api.schemas_common import DataResponse
from api.schemas_system import ApplyPresetRequest, OnboardingStatus
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_utils import safe_http_detail
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from onboarding.doctor import run_doctor
from onboarding.presets import get_all_presets, get_preset

logger = get_logger(__name__)

router = APIRouter(tags=["onboarding"])


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/presets", response_model=DataResponse[List[Dict[str, Any]]], dependencies=[Depends(get_current_user)])
async def list_presets() -> DataResponse:
    """Return all curated starter presets.

    Auth-gated (#6568): the preset catalogue exposes platform capability
    info and should not be enumerable pre-login.
    """
    presets = get_all_presets()
    return DataResponse(data=presets)


@router.get("/doctor", response_model=DataResponse[Dict[str, Any]], dependencies=[Depends(get_current_user)])
async def doctor_report() -> DataResponse:
    """
    Run onboarding doctor scan.

    Returns hardware metrics, service reachability, and a provider recommendation.
    Auth-gated (#6568) — hardware/service info must not leak pre-login.
    """
    report = await run_doctor()
    return DataResponse(data=report)


@router.post(
    "/apply",
    response_model=DataResponse[Dict[str, Any]],
    dependencies=[Depends(check_admin_permission)],
)
async def apply_preset(body: ApplyPresetRequest) -> DataResponse:
    """
    Atomically apply a starter preset.

    All Redis key writes are issued inside a single MULTI/EXEC pipeline
    (``transaction=True``), so a partial failure leaves no half-written
    state in Redis (#6577). Skills this run switched on are switched off
    again if enabling stops with an error, or the Redis transaction fails or
    Redis is not available. A skill that could not be enabled
    is listed with its reason under ``applied.skills_refused`` (#24534).
    """
    preset = get_preset(body.preset_name)
    if preset is None:
        raise HTTPException(status_code=404, detail=f"Preset '{body.preset_name}' not found")

    merged = {**preset, **body.overrides}
    agent_ids: list[str] = merged.get("agents", [])
    skill_names: list[str] = merged.get("skills", [])
    system_prompt: str = merged.get("system_prompt", "")
    llm_tier: str = merged.get("llm_tier", "balanced")

    # --- Skills first (stored on their own; compensating rollback needed on failure) ---
    skill_rollback: list[str] = []
    try:
        activated_skills, refused_skills = await _activate_skills(skill_names, skill_rollback)
    except Exception as exc:
        logger.error("Skill activation failed for '%s': %s", body.preset_name, exc)
        await _rollback_skills(skill_rollback)
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(exc, f"Failed to activate skills for preset '{body.preset_name}'"),
        ) from exc

    # --- Collect every Redis write in one dict (nothing written yet) ---
    redis_writes: dict[str, str] = {
        **{f"agents:enabled:{a}": "1" for a in agent_ids},
        "onboarding:config:system_prompt": system_prompt,
        "onboarding:config:llm_tier": llm_tier,
        "onboarding:preset_applied": "1",
        "onboarding:preset_name": body.preset_name,
    }

    # --- Execute all writes atomically in a single MULTI/EXEC transaction ---
    try:
        from autobot_shared.redis_client import get_async_redis_client

        redis = await get_async_redis_client(database="main")
        if not redis:
            raise ConnectionError("Redis is not available")  # a preset applied in part is rolled back
        pipe = redis.pipeline(transaction=True)
        for key, value in redis_writes.items():
            pipe.set(key, value)
        await pipe.execute()
    except Exception as exc:
        logger.error(
            "Redis transaction failed for preset '%s': %s — rolling back skills",
            body.preset_name,
            exc,
        )
        await _rollback_skills(skill_rollback)
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(exc, f"Failed to apply preset '{body.preset_name}'"),
        ) from exc

    logger.info("Onboarding preset '%s' applied successfully", body.preset_name)
    return DataResponse(
        data={
            "preset": merged,
            "applied": {
                "agents": agent_ids,
                "skills": activated_skills,
                "skills_refused": refused_skills,
                "config": {"system_prompt": "applied", "llm_tier": llm_tier},
            },
        }
    )


@router.get("/status", response_model=OnboardingStatus)
async def onboarding_status() -> OnboardingStatus:
    """Return whether a preset has been applied (#6452).

    Used by the frontend router guard to decide whether to redirect new
    users to /onboarding on first login. No auth required — called before
    the main app loads.

    Fail-open: if Redis is unreachable or read fails, return
    ``preset_applied=True`` so users are never trapped in onboarding by
    infrastructure issues.
    """
    from autobot_shared.redis_client import get_async_redis_client

    try:
        redis = await get_async_redis_client(database="main")
        if not redis:
            return OnboardingStatus(preset_applied=True)
        flag = await redis.get("onboarding:preset_applied")
        applied = flag == "1" or flag == b"1"
        name_value = await redis.get("onboarding:preset_name") if applied else None
        name_value = decode_redis_value(name_value)
        return OnboardingStatus(preset_applied=applied, preset_name=name_value)
    except Exception as exc:
        logger.warning("Could not read preset_applied flag: %s — failing open", exc)
        return OnboardingStatus(preset_applied=True)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _activate_skills(skill_names: list[str], rollback_stack: list) -> tuple[list[str], dict[str, str]]:
    """Enable a preset's skills through the one write path, ``SkillManager.set_enabled`` (#24534).

    Returns the skills now enabled, and the refused ones with the reason. *rollback_stack* gets, for each enabled
    one, what ``_rollback_skills`` needs to put it back: name, stored flag before, and whether it was on.
    """
    from skills.manager import STATE_NOT_SAVED, get_skill_manager

    manager = get_skill_manager()
    await manager.refresh_state()
    activated: list[str] = []
    refused: dict[str, str] = {}
    for skill_name in skill_names:
        skill = manager.registry.get(skill_name)
        was_enabled = bool(skill and skill.enabled)
        try:
            recorded = await manager.recorded_enabled(skill_name)
        except Exception as exc:  # without the old value it could not be put back
            logger.warning("Stored state of preset skill %s unreadable: %s", skill_name, type(exc).__name__)
            refused[skill_name] = STATE_NOT_SAVED
            continue
        result = await manager.set_enabled(skill_name, True)
        if not result["success"]:
            refused[skill_name] = result["error"]
            logger.warning("Preset skill %s was not enabled: %s", skill_name, result["error"])
            continue
        activated.append(skill_name)
        rollback_stack.append((skill_name, recorded, was_enabled))
    return activated, refused


async def _rollback_skills(rollback_stack: list) -> None:
    """Put each skill back as it was; one with no stored flag before is left with none, not with "disabled"."""
    from skills.manager import get_skill_manager

    for skill_name, recorded, was_enabled in reversed(rollback_stack):
        if not await get_skill_manager().restore_enabled(skill_name, recorded, was_enabled):
            logger.error("Skill %s could not be rolled back", skill_name)
