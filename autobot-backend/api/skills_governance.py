# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Skills Governance API — gap detection, draft management, approvals, and governance config."""

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_agent import (
    GapRequest,
    GovernanceModeUpdate,
    SkillApprovalDecision,
)
from api.schemas_code import (
    SkillsApprovalDecisionResponse,
    SkillsApprovalItem,
    SkillsDraftListItem,
    SkillsDraftPromoteResponse,
    SkillsDraftTestResponse,
    SkillsGapResponse,
    SkillsGovernanceConfigResponse,
    SkillsGovernanceUpdateResponse,
)
from api.user_management.dependencies import get_db_session
from api.user_management.human_decider import classify_author_type
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from services.approval_gate_service import ApprovalGateService
from skills.approval_rows import (
    HUB_REQUESTER,
    find_skill_record,
    pending_skill_approvals,
    skill_record_decisions,
    skill_record_id,
)
from skills.db import skills_session_context
from skills.generator import SkillGenerator
from skills.models import (
    GovernanceConfig,
    GovernanceMode,
    SkillApproval,
    SkillPackage,
    SkillState,
)
from skills.promoter import SkillPromoter
from skills.validator import SkillValidator

logger = get_logger(__name__)
# #16368: every route needs an authenticated caller, and every route here also
# needs admin: drafts, approvals and the governance mode are the admin console.
router = APIRouter(dependencies=[Depends(get_current_user)])

_GOVERNANCE_SINGLETON_ID = 1
#: An approved row of the older ``skill_approvals`` table still allows its promotion.
_STATUS_APPROVED = "approved"
_STATUS_REJECTED = "rejected"
_STATUS_PENDING = "pending"


async def _get_skill_draft(session: AsyncSession, skill_id: str) -> SkillPackage:
    """Look up a DRAFT SkillPackage by id; raise 404 if not found."""
    result = await session.execute(select(SkillPackage).where(SkillPackage.id == skill_id))
    skill = result.scalar_one_or_none()
    if skill is None:
        raise HTTPException(status_code=404, detail=f"Skill draft {skill_id} not found")
    return skill


async def _is_approved(session: AsyncSession, db: AsyncSession, skill_id: str) -> bool:
    """Whether a promotion request for this skill is approved and neither store holds a rejection of it."""
    approved, rejected = await skill_record_decisions(db, skill_id)
    older = await session.execute(
        select(SkillApproval)
        .where(SkillApproval.skill_id == skill_id)
        .where(SkillApproval.requested_by != HUB_REQUESTER)
    )
    for row in older.scalars():
        if row.status == _STATUS_APPROVED:
            approved.add(skill_record_id(row.id))
        elif row.status == _STATUS_REJECTED:
            rejected.add(skill_record_id(row.id))
    return bool(approved - rejected)


async def _refuse_if_decided_in_older_store(record_id: str) -> None:
    """409 when the older row this record row is a copy of is no longer pending: that decision stands."""
    async with skills_session_context() as session:
        older = await session.get(SkillApproval, record_id)
    if older is not None and older.status != _STATUS_PENDING:
        raise fixed_refusal(status.HTTP_409_CONFLICT)


def _governance_default() -> Dict[str, Any]:
    """Return the default governance configuration dict."""
    return {"mode": "semi_auto", "gap_detection_enabled": True}


@router.post("/gaps", summary="Generate a skill to fill a capability gap", response_model=SkillsGapResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="detect_gap",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def detect_gap(
    req: GapRequest,
    _: None = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Use the SkillGenerator to produce a draft skill for the described task."""
    gen = SkillGenerator()
    try:
        pkg = await gen.generate(req.task)
    except Exception as exc:  # intentionally broad: LLM call can fail in many ways
        logger.warning("Skill generation failed: %s", exc)
        return {"success": False, "errors": ["Skill generation failed"], "draft": None}

    validator = SkillValidator()
    result = await validator.validate(pkg["skill_md"], pkg.get("skill_py"))

    if not result.valid:
        return {
            "success": False,
            "errors": result.errors,
            "draft": pkg,
        }

    skill = SkillPackage(
        name=pkg["name"],
        skill_md=pkg["skill_md"],
        skill_py=pkg.get("skill_py"),
        manifest=pkg.get("manifest", {}),
        state=SkillState.DRAFT,
        gap_reason=req.task,
    )
    async with skills_session_context() as session:
        session.add(skill)
        await session.flush()
        await session.refresh(skill)

    logger.info("Created skill draft: %s (gap: %s)", skill.name, req.task)
    return {
        "success": True,
        "draft_id": skill.id,
        "name": skill.name,
        "tools_found": result.tools_found,
    }


@router.get("/drafts", summary="List all skill drafts", response_model=List[SkillsDraftListItem])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_drafts",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def list_drafts(_: None = Depends(check_admin_permission)) -> List[Dict[str, Any]]:
    """Return all SkillPackage records in DRAFT state."""
    async with skills_session_context() as session:
        result = await session.execute(select(SkillPackage).where(SkillPackage.state == SkillState.DRAFT))
        drafts = result.scalars().all()
    return [
        {
            "id": d.id,
            "name": d.name,
            "version": d.version,
            "gap_reason": d.gap_reason,
            "created_at": d.created_at,
            "trust_level": d.trust_level,
        }
        for d in drafts
    ]


@router.post("/drafts/{skill_id}/test", summary="Validate a skill draft", response_model=SkillsDraftTestResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="test_draft",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def test_draft(
    skill_id: str,
    _: None = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Run the SkillValidator against an existing draft and return results."""
    async with skills_session_context() as session:
        skill = await _get_skill_draft(session, skill_id)
        skill_md = skill.skill_md
        skill_py: str | None = skill.skill_py

    result = await SkillValidator().validate(skill_md, skill_py)
    return {
        "valid": result.valid,
        "errors": result.errors,
        "tools_found": result.tools_found,
    }


@router.post(
    "/drafts/{skill_id}/promote", summary="Promote a draft skill to builtin", response_model=SkillsDraftPromoteResponse
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="promote_draft",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def promote_draft(
    skill_id: str,
    _: None = Depends(check_admin_permission),
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Promote an approved draft skill to the builtin skills directory."""
    async with skills_session_context() as session:
        skill = await _get_skill_draft(session, skill_id)
        if skill.state != SkillState.DRAFT:
            raise HTTPException(
                status_code=409,
                detail=f"Skill '{skill.name}' is already in state '{skill.state}', not DRAFT",
            )

        cfg_row = await session.scalar(select(GovernanceConfig))
        mode = cfg_row.mode if cfg_row else GovernanceMode.SEMI_AUTO

        if mode == GovernanceMode.SEMI_AUTO and not await _is_approved(session, db, skill_id):
            raise HTTPException(
                status_code=403,
                detail="Governance is SEMI_AUTO: skill must be approved before promotion",
            )

        try:
            promoted_path = await SkillPromoter().promote(
                name=skill.name,
                skill_md=skill.skill_md,
                skill_py=skill.skill_py,
            )
        except Exception as exc:  # intentionally broad: promoter can fail due to FS/git/IO errors
            logger.error("Skill promotion failed for '%s': %s", skill.name, exc)
            raise HTTPException(status_code=500, detail="Internal server error") from exc
        skill.state = SkillState.BUILTIN
        skill.promoted_at = now_utc()

    logger.info("Promoted skill %s to builtin: %s", skill.name, promoted_path)
    return {"promoted": True, "path": promoted_path, "name": skill.name}


@router.get("/approvals", summary="List pending skill approvals", response_model=List[SkillsApprovalItem])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_approvals",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def list_approvals(
    _: None = Depends(check_admin_permission),
    db: AsyncSession = Depends(get_db_session),
) -> List[Dict[str, Any]]:
    """Return the pending skill approvals."""
    return await pending_skill_approvals(db)


@router.post(
    "/approvals/{approval_id}",
    summary="Approve or reject a skill approval",
    response_model=SkillsApprovalDecisionResponse,
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="decide_approval",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def decide_approval(
    approval_id: str,
    body: SkillApprovalDecision,
    _: None = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Update an approval record with an approve or reject decision."""
    record = await find_skill_record(db, approval_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Approval {approval_id} not found")
    await _refuse_if_decided_in_older_store(str(record.id))
    service = ApprovalGateService(db)
    decide = service.approve if body.approved else service.reject
    try:
        decided = await decide(
            record.id,
            current_user["username"],
            body.notes or None,
            author_type=classify_author_type(current_user),
        )
    except ValueError:  # already decided: the first decision stands
        raise fixed_refusal(status.HTTP_409_CONFLICT)
    logger.info("Approval %s set to: %s", approval_id, decided.status)
    return {"approval_id": approval_id, "status": decided.status}


@router.get("/", summary="Get current governance configuration", response_model=SkillsGovernanceConfigResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_governance",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def get_governance(_: None = Depends(check_admin_permission)) -> Dict[str, Any]:
    """Return the active GovernanceConfig, or the default if none exists."""
    async with skills_session_context() as session:
        result = await session.execute(select(GovernanceConfig))
        config = result.scalar_one_or_none()
    if config is None:
        return _governance_default()
    return {
        "mode": config.mode,
        "default_trust_level": config.default_trust_level,
        "gap_detection_enabled": config.gap_detection_enabled,
        "self_generation_enabled": config.self_generation_enabled,
        "updated_at": config.updated_at,
    }


@router.put("/", summary="Update the governance mode", response_model=SkillsGovernanceUpdateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_governance",
    error_code_prefix="SKILLS_GOVERNANCE",
)
async def update_governance(
    body: GovernanceModeUpdate,
    _: None = Depends(check_admin_permission),
) -> Dict[str, Any]:
    """Update the governance mode in GovernanceConfig (upsert singleton row)."""
    async with skills_session_context() as session:
        result = await session.execute(select(GovernanceConfig))
        config = result.scalar_one_or_none()
        if config is None:
            config = GovernanceConfig(id=_GOVERNANCE_SINGLETON_ID, mode=body.mode)
            session.add(config)
        else:
            config.mode = body.mode
            config.updated_at = now_utc()

    logger.info("Governance mode updated to: %s", body.mode)
    return {"mode": body.mode}
