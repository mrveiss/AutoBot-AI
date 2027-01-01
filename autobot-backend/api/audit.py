# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Audit Log Query API for AutoBot

Provides secure endpoints for querying and analyzing security audit logs.
Access restricted to admin users only.

Endpoints:
- GET /api/audit/logs - Query audit logs with filters
- GET /api/audit/statistics - Get audit logging statistics
- GET /api/audit/session/{session_id} - Get audit trail for specific session
- GET /api/audit/user/{user_id} - Get audit trail for specific user
- GET /api/audit/failures - Get failed/denied operations for security monitoring
- POST /api/audit/cleanup - Trigger cleanup of old audit logs (admin only)
- GET /api/audit/integrity - Last audit-chain verification and the chain's current head (admin only)
- POST /api/audit/integrity/verify - Run the audit-chain verification (admin only, human only)
- POST /api/audit/integrity/acceptance-requests - PROPOSE accepting the open findings (admin only, human only)
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api.approval_gates_requester import actor_names, is_actor_id
from api.schemas_audit import (
    AuditAcceptanceRequest,
    AuditAcceptanceResponse,
    AuditIntegrityReport,
    AuditIntegrityRequest,
    AuditIntegrityStatus,
    AuditQueryResponse,
)
from api.schemas_system import (
    AuditCleanupData,
    AuditCleanupRequest,
    AuditOperationsData,
    AuditStatisticsResponse,
)
from api.user_management.dependencies import get_db_session
from api.user_management.human_decider import require_interactive_human
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.audit_chain_writer import ChainKeyUnavailable
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams
from autobot_shared.time_utils import parse_utc_iso
from autobot_shared.user_management.user_service_errors import DuplicateUserError
from security.human_admin import refuse_service_principal
from services.approval_gate_service import ApprovalGateService
from services.audit import integrity
from services.audit.acceptance import as_record
from services.audit.chain_watch import StartBeyondHead, last_result, verify_now
from services.audit.integrity import IntegrityReport, current_head, report_summary
from services.audit.taxonomy import AuditAction
from services.audit_acceptance_action import ACTION as ACCEPT_ACTION
from services.audit_acceptance_action import RESOURCE as ACCEPT_RESOURCE
from services.audit_acceptance_action import SCOPE, describe_acceptance, register_audit_findings_accept
from services.audit_logger import AuditResult, get_audit_logger
from services.kb_cleanup_proposals import (
    cleanup_proposal,
    create_proposal_once,
    find_pending_proposal,
    record_cleanup_proposed,
)
from user_management.database import db_session_context
from user_management.services.user_service import UserService
from utils.catalog_http_exceptions import (
    raise_server_error,
    raise_validation_error,
)

router = APIRouter(prefix="/audit", tags=["audit"])
logger = get_logger(__name__)

#: One verification at a time per process: it streams the whole chain, so a second run only adds load (#17219).
_verify_in_flight = asyncio.Lock()

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_audit_findings_accept()


def _build_query_dict(
    start_time: str | None,
    end_time: str | None,
    operation: str | None,
    user_id: str | None,
    session_id: str | None,
    vm_name: str | None,
    result: AuditResult | None,
    limit: int,
    offset: int,
) -> dict:
    """Build query parameters dictionary for response.

    Issue #665: Extracted from query_audit_logs to reduce function length.
    """
    return {
        "start_time": start_time,
        "end_time": end_time,
        "operation": operation,
        "user_id": user_id,
        "session_id": session_id,
        "vm_name": vm_name,
        "result": result,
        "limit": limit,
        "offset": offset,
    }


#: A user-DB blip (driver, connection or OS level) must not turn an audit read into a 500.
# DuplicateUserError: an ambiguous case-variant pair (#22425) must degrade to the raw filter, not a 500.
_USER_DB_ERRORS = (SQLAlchemyError, OSError, DuplicateUserError)


async def _actor_filter(user_id: str | None) -> list[str] | None:
    """The stored actor values a ``user_id`` filter matches (#22338).

    An id-form value queries as-is. Anything else is a username: it matches that user's id (rows written since
    the actor became the id) and the raw value (rows written before, which stored the name). A name with no user
    row, or a lookup that fails, still matches the raw value.
    """
    if not user_id:
        return None
    if is_actor_id(user_id):
        return [user_id]
    try:
        async with db_session_context() as session:
            user = await UserService(session).get_user_by_username(user_id)
    except _USER_DB_ERRORS:
        logger.warning("audit user filter could not be resolved as a username; using it as typed", exc_info=True)
        return [user_id]
    return [user_id, str(user.id)] if user else [user_id]


async def _entry_dicts(entries) -> list[dict]:
    """The response rows, each with ``user_name``: its actor id resolved to a display name in one batch (#22338).

    ``service:<caller>``, ``system`` and an id with no user row get no name, so the client shows the stored value.
    """
    rows = [e.to_response_dict() for e in entries]
    try:
        async with db_session_context() as session:
            names = await actor_names(session, (r.get("user_id") or "" for r in rows))
    except _USER_DB_ERRORS:
        logger.warning("audit actor names could not be resolved; showing the raw ids", exc_info=True)
        return rows
    return [{**r, "user_name": names.get(r.get("user_id") or "")} for r in rows]


@router.get("/logs", response_model=AuditQueryResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="query_audit_logs",
    error_code_prefix="AUDIT",
)
async def query_audit_logs(
    request: Request,
    start_time: str | None = Query(None, description="Start time (ISO format)"),
    end_time: str | None = Query(None, description="End time (ISO format)"),
    operation: str | None = Query(None, description="Operation filter"),
    user_id: str | None = Query(None, description="User filter: a user id, a username or service:<caller>"),
    session_id: str | None = Query(None, description="Session filter"),
    vm_name: str | None = Query(None, description="VM filter"),
    result: AuditResult | None = Query(None, description="Result filter"),
    pagination: PaginationParams = Depends(),
    admin_check: bool = Depends(check_admin_permission),
):
    """Query audit logs with filters. Issue #665: Refactored with helper.

    Requires admin permission. Filters: operation, user_id, session_id, vm_name, result.
    Time format: ISO 8601. Pagination: limit (1-1000), offset.
    """
    try:
        audit_logger = await get_audit_logger()
        start_dt = parse_utc_iso(start_time) if start_time else None
        end_dt = parse_utc_iso(end_time) if end_time else None

        entries = await audit_logger.query(
            start_time=start_dt,
            end_time=end_dt,
            operation=operation,
            user_ids=await _actor_filter(user_id),
            session_id=session_id,
            vm_name=vm_name,
            result=result,
            limit=pagination.limit + 1,
            offset=pagination.offset,
        )

        has_more = len(entries) > pagination.limit
        if has_more:
            entries = entries[: pagination.limit]

        return AuditQueryResponse(
            success=True,
            total_returned=len(entries),
            has_more=has_more,
            entries=await _entry_dicts(entries),
            query=_build_query_dict(
                start_time,
                end_time,
                operation,
                user_id,
                session_id,
                vm_name,
                result,
                pagination.limit,
                pagination.offset,
            ),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Audit log query failed: %s", e)
        raise_server_error("API_0003", "Audit log query error")


@router.get("/statistics", response_model=AuditStatisticsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_audit_statistics",
    error_code_prefix="AUDIT",
)
async def get_audit_statistics(request: Request, admin_check: bool = Depends(check_admin_permission)):
    """
    Get audit logging statistics

    Requires admin permission. Returns overall audit system health and metrics.
    """
    try:
        audit_logger = await get_audit_logger()
        stats = await audit_logger.get_statistics()

        return AuditStatisticsResponse(
            success=True,
            statistics=stats,
            vm_info={
                # display_host resolves a routable host when vm_source is a
                # bind-all/loopback address (e.g. 0.0.0.0 in prod) — #10502 #11.
                "vm_source": audit_logger.display_host,
                "vm_name": audit_logger.vm_name,
            },
        )

    except Exception as e:
        logger.error("Failed to get audit statistics: %s", e)
        raise_server_error("API_0003", "Statistics error")


@router.get("/session/{session_id}", response_model=AuditQueryResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_session_audit_trail",
    error_code_prefix="AUDIT",
)
async def get_session_audit_trail(
    request: Request,
    session_id: str,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get complete audit trail for a specific session

    Requires admin permission. Returns all audit entries associated with
    the specified session ID, sorted by timestamp.
    """
    try:
        audit_logger = await get_audit_logger()

        # Query last 30 days for session activity
        end_time = datetime.now(tz=timezone.utc)
        start_time = end_time - timedelta(days=30)

        entries = await audit_logger.query(start_time=start_time, end_time=end_time, session_id=session_id, limit=1000)

        # Issue #372: Use model method to reduce feature envy
        entry_dicts = await _entry_dicts(entries)

        return AuditQueryResponse(
            success=True,
            total_returned=len(entry_dicts),
            has_more=False,
            entries=entry_dicts,
            query={"session_id": session_id},
        )

    except Exception as e:
        logger.error("Session audit trail query failed: %s", e)
        raise_server_error("API_0003", "Session audit query error")


@router.get("/user/{user_id}", response_model=AuditQueryResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_user_audit_trail",
    error_code_prefix="AUDIT",
)
async def get_user_audit_trail(
    request: Request,
    user_id: str,
    days: int = Query(7, ge=1, le=90, description="Days of history to retrieve"),
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get audit trail for a specific user

    Requires admin permission. Returns all audit entries for the specified
    user within the requested time period; ``user_id`` is an id or a username (``_actor_filter``).
    """
    try:
        audit_logger = await get_audit_logger()
        end_time = datetime.now(tz=timezone.utc)
        start_time = end_time - timedelta(days=days)

        user_ids = await _actor_filter(user_id)
        entries = await audit_logger.query(start_time=start_time, end_time=end_time, user_ids=user_ids, limit=1000)

        # Issue #372: Use model method to reduce feature envy
        entry_dicts = await _entry_dicts(entries)

        return AuditQueryResponse(
            success=True,
            total_returned=len(entry_dicts),
            has_more=False,
            entries=entry_dicts,
            query={"user_id": user_id, "days": days},
        )

    except Exception as e:
        logger.error("User audit trail query failed: %s", e)
        raise_server_error("API_0003", "User audit query error")


@router.get("/failures", response_model=AuditQueryResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_failed_operations",
    error_code_prefix="AUDIT",
)
async def get_failed_operations(
    request: Request,
    hours: int = Query(24, ge=1, le=168, description="Hours of history to check"),
    result_filter: AuditResult = Query("denied", description="Result type to filter"),
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Get failed or denied operations for security monitoring

    Requires admin permission. Returns audit entries for operations that
    failed or were denied, useful for security incident analysis.

    **Result Types:**
    - denied: Permission denied / unauthorized
    - failed: Operation failed
    - error: System error occurred
    """
    try:
        audit_logger = await get_audit_logger()

        end_time = datetime.now(tz=timezone.utc)
        start_time = end_time - timedelta(hours=hours)

        entries = await audit_logger.query(start_time=start_time, end_time=end_time, result=result_filter, limit=500)

        # Issue #372: Use model method to reduce feature envy
        entry_dicts = await _entry_dicts(entries)

        return AuditQueryResponse(
            success=True,
            total_returned=len(entry_dicts),
            has_more=False,
            entries=entry_dicts,
            query={"result_filter": result_filter, "hours": hours},
        )

    except Exception as e:
        logger.error("Failed operations query error: %s", e)
        raise_server_error("API_0003", "Failed operations query error")


@router.post("/cleanup", response_model=AuditCleanupData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_old_logs",
    error_code_prefix="AUDIT",
)
async def cleanup_old_logs(
    request: Request,
    cleanup_request: AuditCleanupRequest,
    _human: None = Depends(refuse_service_principal),
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Trigger cleanup of old audit logs

    Requires admin permission and confirmation. Deletes audit logs older
    than the specified retention period.

    **WARNING:** This operation is irreversible. Deleted logs cannot be recovered.
    """
    try:
        if not cleanup_request.confirm:
            raise_validation_error("API_0001", "Cleanup requires confirmation (set 'confirm' to true)")

        audit_logger = await get_audit_logger()

        # Perform cleanup
        await audit_logger.cleanup_old_logs(days_to_keep=cleanup_request.days_to_keep)

        return {
            "success": True,
            "message": (f"Audit logs older than {cleanup_request.days_to_keep} days have been deleted"),
            "days_retained": cleanup_request.days_to_keep,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Audit log cleanup failed: %s", e)
        raise_server_error("API_0003", "Cleanup error")


@router.get("/operations", response_model=AuditOperationsData)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_operation_types",
    error_code_prefix="AUDIT",
)
async def list_operation_types(request: Request, admin_check: bool = Depends(check_admin_permission)):
    """
    List all available operation types for filtering

    Returns categorized list of all security operations that can be
    audited and filtered.
    """
    try:
        from services.audit_logger import OPERATION_CATEGORIES

        # Group operations by category
        categories = {}
        for operation, category in OPERATION_CATEGORIES.items():
            if category not in categories:
                categories[category] = []
            categories[category].append(operation)

        return {
            "success": True,
            "categories": categories,
            "total_operations": len(OPERATION_CATEGORIES),
        }

    except Exception as e:
        logger.error("Failed to list operations: %s", e)
        raise_server_error("API_0003", "Operation listing error")


@router.get("/integrity", response_model=AuditIntegrityStatus)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_audit_integrity",
    error_code_prefix="AUDIT",
)
async def get_audit_integrity(request: Request, admin_check: bool = Depends(check_admin_permission)):
    """The last recorded chain verification of any process and the chain's current head (#17219, #22005)."""
    async with db_session_context() as session:
        head_seq, head_hash = await current_head(session)
    return {
        "last_result": await last_result(),
        "head_seq": head_seq,
        "head_hash": head_hash,
    }


@router.post("/integrity/verify", response_model=AuditIntegrityReport)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="verify_audit_integrity",
    error_code_prefix="AUDIT",
)
async def verify_audit_integrity(
    request: Request,
    body: AuditIntegrityRequest | None = None,
    _human: None = Depends(refuse_service_principal),
    admin_check: bool = Depends(check_admin_permission),
):
    """Verify the audit hash chain now. A failed verification is reported, never enforced (#17219)."""
    return report_summary(await _verify_one_at_a_time(body.from_seq if body else None))


async def _verify_one_at_a_time(from_seq: int | None) -> IntegrityReport:
    """One verification on demand, refused while another runs."""
    if _verify_in_flight.locked():
        raise HTTPException(status_code=409, detail="An audit chain verification is already running")
    async with _verify_in_flight:
        try:
            return await verify_now(from_seq)
        except StartBeyondHead as exc:
            raise HTTPException(status_code=422, detail="from_seq is past the end of the audit chain") from exc
        except ChainKeyUnavailable as exc:
            logger.error("Audit chain verification cannot run: the chain key is unavailable")
            raise HTTPException(status_code=503, detail="The audit chain key is unavailable") from exc


_ACCEPTANCE_PENDING = "An acceptance of audit findings is already waiting for a decision"


def _acceptable_findings(report: IntegrityReport) -> list[dict]:
    """The open findings of *report* a proposal can name; 409 when there are none, or too many to be seen."""
    if report.acceptable_total > integrity.MAX_ACCEPTABLE_FINDINGS:
        raise HTTPException(409, "Too many open findings to review in one acceptance; see AUDIT_SYSTEMS.md")
    if not report.acceptable:
        raise HTTPException(409, "There is no open finding that can be accepted")
    return [as_record(finding) for finding in report.acceptable]


async def _create_acceptance_proposal(
    service: ApprovalGateService,
    current_user: dict,
    findings: list[dict],
    reason: str,
    others: int,
    approval_id: uuid.UUID,
):
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    await record_cleanup_proposed(
        approval_id,
        current_user,
        operation=AuditAction.AUDIT_FINDINGS_ACCEPT_PROPOSED.value,
        resource=ACCEPT_RESOURCE,
    )
    return await service.create_approval(
        **cleanup_proposal(
            current_user,
            title=f"Accept {len(findings)} audit chain finding(s)",
            description=describe_acceptance(findings, reason, others),
            context={"action": ACCEPT_ACTION, "scope": SCOPE, "findings": findings, "reason": reason},
            approval_id=approval_id,
        )
    )


async def _propose_acceptance_once(
    service: ApprovalGateService, current_user: dict, findings: list[dict], reason: str, others: int
):
    """Create the proposal; 409 when another one was created meanwhile, whose findings and reason are not these."""
    created: list[uuid.UUID] = []

    async def _create(approval_id: uuid.UUID):
        created.append(approval_id)
        return await _create_acceptance_proposal(service, current_user, findings, reason, others, approval_id)

    approval = await create_proposal_once(
        service, ACCEPT_ACTION, "scope", SCOPE, _create, current_user=current_user, resource=ACCEPT_RESOURCE
    )
    if approval.id not in created:
        raise HTTPException(409, _ACCEPTANCE_PENDING)
    return approval


@router.post("/integrity/acceptance-requests", response_model=AuditAcceptanceResponse, status_code=201)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="propose_audit_acceptance",
    error_code_prefix="AUDIT",
)
async def propose_audit_acceptance(
    request: Request,
    body: AuditAcceptanceRequest,
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _human: None = Depends(refuse_service_principal),
    admin_check: bool = Depends(check_admin_permission),
):
    """Verify, then PROPOSE accepting the open findings (#23983) -- a request, not an acceptance."""
    require_interactive_human(current_user, "audit finding acceptance proposal")
    service = ApprovalGateService(session)
    if await find_pending_proposal(service, ACCEPT_ACTION, "scope", SCOPE):
        raise HTTPException(409, _ACCEPTANCE_PENDING)
    report = await _verify_one_at_a_time(None)
    findings = _acceptable_findings(report)
    others = report.finding_counts.total() - report.acceptable_total
    approval = await _propose_acceptance_once(service, current_user, findings, body.reason, others)
    return AuditAcceptanceResponse(
        approval_id=str(approval.id),
        status=approval.status,
        finding_count=len(findings),
        not_acceptable_count=others,
    )
