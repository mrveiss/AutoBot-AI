# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
WorkflowPermissionService (#2152)

Provides per-workflow access control (grant, revoke, check) and the
workflow audit trail (log_action), recorded through the canonical audit service (#18284).

Roles and their capabilities:
  owner  — full control, can grant/revoke permissions
  editor — create, edit, delete the workflow
  runner — execute / trigger the workflow
  viewer — read-only access
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, cast

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from models.workflow_audit import WorkflowAuditLog
from models.workflow_permission import WorkflowPermission
from services.audit.audit import query_filtered, record_committed
from services.audit.taxonomy import AuditAction, AuditCategory, AuditEvent, AuditFilter, action_name

logger = get_logger(__name__)

#: ``resource_type`` of every workflow row in the audit trail.
AUDIT_RESOURCE_TYPE = "workflow"

# Ordered from most to least privileged; used for hierarchy checks.
ROLE_HIERARCHY = ["owner", "editor", "runner", "viewer"]

# Minimum role required for each action type.
ROLE_REQUIRED: Dict[str, str] = {
    "view": "viewer",
    "run": "runner",
    "edit": "editor",
    "create": "editor",
    "delete": "owner",
    "approve": "owner",
    "grant": "owner",
    "revoke": "owner",
}


def _role_satisfies(user_role: str, required_role: str) -> bool:
    """
    Return True when *user_role* is at least as privileged as *required_role*.

    Roles not present in ROLE_HIERARCHY are treated as unprivileged.

    Args:
        user_role: The role the user actually holds.
        required_role: The minimum role needed for the action.
    """
    try:
        user_idx = ROLE_HIERARCHY.index(user_role)
        required_idx = ROLE_HIERARCHY.index(required_role)
        return user_idx <= required_idx
    except ValueError:
        return False


class WorkflowPermissionService:
    """
    Per-workflow RBAC service (#2152).

    Each method expects a live AsyncSession injected by the caller.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------
    # Permission checks
    # ------------------------------------------------------------------

    async def check_permission(
        self,
        user_id: str,
        workflow_id: str,
        action: str,
    ) -> bool:
        """
        Return True when *user_id* may perform *action* on *workflow_id*.

        Args:
            user_id: The caller's canonical principal id (``autobot_shared.principal``), never a username.
            workflow_id: Target workflow identifier.
            action: One of the keys in ROLE_REQUIRED.
        """
        if not user_id:  # no identity is never a subject: there is no shared "" grant (#22180)
            return False
        required_role = ROLE_REQUIRED.get(action, "owner")
        row = await self._fetch_permission(user_id, workflow_id)
        if row is None:
            return False
        return _role_satisfies(row.role, required_role)

    async def _fetch_permission(self, user_id: str, workflow_id: str) -> WorkflowPermission | None:
        """Retrieve the permission row for (user_id, workflow_id), or None."""
        stmt = select(WorkflowPermission).where(
            WorkflowPermission.user_id == user_id,
            WorkflowPermission.workflow_id == workflow_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    # ------------------------------------------------------------------
    # Permission mutations
    # ------------------------------------------------------------------

    async def grant_permission(
        self,
        workflow_id: str,
        user_id: str,
        role: str,
        granted_by: str,
    ) -> WorkflowPermission:
        """
        Grant *role* on *workflow_id* to *user_id* (upsert).

        Raises ValueError when *role* is not in ROLE_HIERARCHY.

        Args:
            workflow_id: Target workflow identifier.
            user_id: User receiving the role.
            role: One of owner | editor | runner | viewer.
            granted_by: User performing the grant.
        """
        if role not in ROLE_HIERARCHY:
            raise ValueError(f"Invalid workflow role '{role}'")

        perm = await self._fetch_permission(user_id, workflow_id)
        if perm is None:
            perm = WorkflowPermission(
                workflow_id=workflow_id,
                user_id=user_id,
                role=role,
                granted_by=granted_by,
            )
            self.session.add(perm)
            try:
                await self.session.flush()
            except IntegrityError:
                await self.session.rollback()
                perm = await self._fetch_permission(user_id, workflow_id)
                if perm is None:
                    raise
                perm.role = role
                perm.granted_by = granted_by
        else:
            perm.role = role
            perm.granted_by = granted_by
        await self.session.commit()
        await self.session.refresh(perm)
        logger.info(
            "Workflow permission granted: workflow=%s user=%s role=%s by=%s",
            workflow_id,
            user_id,
            role,
            granted_by,
        )
        return perm

    async def grant_owner(self, workflow_id: str, user_id: str) -> WorkflowPermission:
        """
        Convenience wrapper — assign owner role to the workflow creator (#2152).

        Args:
            workflow_id: Newly created workflow identifier.
            user_id: Creator's user identifier.
        """
        return await self.grant_permission(
            workflow_id=workflow_id,
            user_id=user_id,
            role="owner",
            granted_by=user_id,
        )

    async def revoke_permission(
        self,
        workflow_id: str,
        user_id: str,
        revoked_by: str,
    ) -> bool:
        """
        Remove the permission entry for *user_id* on *workflow_id*.

        Returns True when a row was deleted, False when none existed.

        Args:
            workflow_id: Target workflow identifier.
            user_id: User losing access.
            revoked_by: User performing the revocation.
        """
        stmt = delete(WorkflowPermission).where(
            WorkflowPermission.workflow_id == workflow_id,
            WorkflowPermission.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        deleted = result.rowcount > 0
        if deleted:
            logger.info(
                "Workflow permission revoked: workflow=%s user=%s by=%s",
                workflow_id,
                user_id,
                revoked_by,
            )
        return deleted

    # ------------------------------------------------------------------
    # Permission queries
    # ------------------------------------------------------------------

    async def get_permissions(self, workflow_id: str) -> List[WorkflowPermission]:
        """
        Return all permission entries for *workflow_id*.

        Args:
            workflow_id: Target workflow identifier.
        """
        stmt = select(WorkflowPermission).where(WorkflowPermission.workflow_id == workflow_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    # ------------------------------------------------------------------
    # Audit logging
    # ------------------------------------------------------------------

    async def log_action(
        self,
        user_id: str,
        workflow_id: str,
        action: AuditAction,
        details: Dict[str, Any] | None = None,
    ) -> None:
        """
        Record a workflow lifecycle event in the canonical audit trail (#2152, #18284).

        Never raises: the audit service logs and counts a write it could not make.

        Args:
            user_id: User performing the action.
            workflow_id: Target workflow identifier.
            action: A ``workflow.*`` audit action.
            details: Optional structured metadata for the entry.
        """
        await record_committed(
            AuditEvent(
                category=AuditCategory.SECURITY,
                action=action_name(action),
                actor_id=user_id,
                resource_type=AUDIT_RESOURCE_TYPE,
                resource_id=workflow_id,
                metadata=details or {},
            )
        )

    async def get_audit_log(
        self,
        workflow_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Return audit entries for *workflow_id*, newest first.

        Reads the canonical trail and, read only, the rows written to ``workflow_audit_log``
        before the switch (#18284). Raises ``AuditStoreUnavailable`` rather than answering
        with part of the history.

        Args:
            workflow_id: Target workflow identifier.
            limit: Maximum rows to return (1-1000).
            offset: Pagination offset.
        """
        window = offset + limit
        flt = AuditFilter(category=AuditCategory.SECURITY, resource_type=AUDIT_RESOURCE_TYPE, resource_id=workflow_id)
        entries = [_from_event(event) for event in await query_filtered(flt, limit=window)]
        entries += [_from_row(row) for row in await self._rows_before_switch(workflow_id, window)]
        entries.sort(key=lambda pair: pair[0], reverse=True)
        return [entry for _, entry in entries[offset:window]]

    async def _rows_before_switch(self, workflow_id: str, limit: int) -> List[WorkflowAuditLog]:
        """The newest *limit* rows of the retired table; nothing writes it any more."""
        stmt = (
            select(WorkflowAuditLog)
            .where(WorkflowAuditLog.workflow_id == workflow_id)
            .order_by(WorkflowAuditLog.timestamp.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


def _entry(when: datetime, **fields: Any) -> tuple[datetime, Dict[str, Any]]:
    return when, {"timestamp": when.isoformat(), **fields}


def _from_event(event: Dict[str, Any]) -> tuple[datetime, Dict[str, Any]]:
    """A canonical audit event in the shape the workflow audit API has always answered with."""
    return _entry(
        datetime.fromtimestamp(event["occurred_at"], tz=timezone.utc),
        id=event["id"],
        user_id=event["actor_id"],
        workflow_id=event["resource_id"],
        action=event["action"].removeprefix(f"{AUDIT_RESOURCE_TYPE}."),
        details=event["metadata"] or None,
    )


def _from_row(row: WorkflowAuditLog) -> tuple[datetime, Dict[str, Any]]:
    return _entry(
        cast(datetime, row.timestamp),
        id=str(row.id),
        user_id=row.user_id,
        workflow_id=row.workflow_id,
        action=row.action,
        details=row.details,
    )
