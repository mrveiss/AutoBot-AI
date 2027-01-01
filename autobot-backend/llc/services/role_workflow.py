# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attach and detach workflows on a role (#14221 step 5).

The attachment belongs to the role, so a change of holder moves nothing here —
that is the point of #14221. Offboarding (step 4) therefore has nothing to
transfer for workflows: they were never the occupant's.

Two guards matter more than the CRUD:

* the role must exist **in this company** (#14222's orphan-reference shape), and
* the workflow must belong to **the same company**.

The second one has a wrinkle worth stating: ``Workflow.company_id`` is
**nullable**, because rows backfilled from Redis carry no company attribution
(``source = legacy_redis_unattributed``). Attaching one of those to a company's
role would give that company a workflow nobody has established it owns.

The NULL case gets its own error rather than being folded into the ownership
mismatch, so the caller can tell "does not exist" apart from "exists but is
unattributed, and needs reconciling" — those call for different fixes.

#14271: ``_require_workflow`` used to run one *unscoped* ``SELECT ... WHERE
workflow_id = :workflow_id`` — sound only while ``workflow_id`` was a global
primary key, since exactly one row could ever match. Now that
``UNIQUE (company_id, workflow_id)`` allows the same string in more than one
company, that query could return an arbitrary row belonging to a company the
caller has nothing to do with, and — worse — the resulting "does not belong
to company X" message was a cross-tenant presence oracle for a client-supplied
id, the exact defect class #14271 exists to close. The check is now two
queries, each scoped to a company this caller is already allowed to see
(their own, or the unattributed-legacy set), so it never reads — and never
reports on — another company's row.
"""

from __future__ import annotations

import uuid
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.workflow import Workflow
from user_management.models.role import Role

from ..models.role_workflow import LLCRoleWorkflow
from .authz import require_company_admin
from .company_os.errors import CompanyOsError, CompanyOsNotFound
from .role_attachment import RoleAttachmentService


class RoleWorkflowService(RoleAttachmentService):
    """Company-scoped attachment of workflows to roles."""

    model = LLCRoleWorkflow
    key = "workflow_id"
    kind = "role_workflow"
    noun = "workflow"

    async def _require_workflow(self, session: AsyncSession, company_id: uuid.UUID, workflow_id: str) -> None:
        """The workflow must exist and belong to this company.

        A NULL ``company_id`` is refused distinctly from a missing row: it means
        the workflow predates company attribution, not that it is absent.

        #14271: each query below is scoped to a company this caller is
        entitled to see (their own, or the unattributed-legacy rows) — never
        to ``workflow_id`` alone. A workflow that exists, but belongs to a
        *different* company, is therefore indistinguishable from one that
        does not exist at all: reporting the two differently would be a
        cross-tenant presence oracle for a client-supplied id.

        The ``company_id == company_id`` query below may use
        ``scalar_one_or_none()`` safely: ``UNIQUE(company_id, workflow_id)``
        guarantees at most one row for any concrete (non-NULL) company_id.
        The ``company_id IS NULL`` query cannot make that assumption — SQL
        unique-constraint semantics treat every NULL as distinct from every
        other NULL, so two legacy rows (e.g. from two backfill runs) can
        legally share a ``workflow_id`` with ``company_id`` both NULL. This
        branch only needs to know whether *any* such row exists — every
        matching row produces the identical "no company attribution" refusal
        regardless of which one is read — so ``.first()`` is the correct,
        deliberate choice here, not merely a way to avoid
        ``MultipleResultsFound``.
        """
        own = await session.execute(
            select(Workflow.kind).where(
                Workflow.workflow_id == workflow_id,
                Workflow.company_id == company_id,
            )
        )
        own_kind = own.scalar_one_or_none()
        if own_kind == "meta_skill":
            raise CompanyOsError(f"workflow {workflow_id!r} is a meta skill; roles hold meta skills as skills")
        if own_kind is not None:
            return

        unattributed = await session.execute(
            select(Workflow.workflow_id).where(
                Workflow.workflow_id == workflow_id,
                Workflow.company_id.is_(None),
            )
        )
        if unattributed.first() is not None:
            raise CompanyOsError(
                f"workflow {workflow_id!r} has no company attribution and cannot be " "attached to a role"
            )

        raise CompanyOsNotFound(f"workflow {workflow_id!r} does not exist")

    async def attach(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        workflow_id: str,
        actor_user_id: uuid.UUID,
    ) -> LLCRoleWorkflow:
        if company_id is None or role_id is None or not (workflow_id or "").strip():
            raise CompanyOsError("company_id, role_id and workflow_id are all required")

        # Attaching a workflow to a role changes what every current and future
        # holder of that role runs, so it is an admin action — same gate as
        # occupancy and permissions.
        await self._admit(session, company_id, role_id, actor_user_id)
        await self._require_workflow(session, company_id, workflow_id)
        return await self._add(session, company_id, role_id, workflow_id, actor_user_id)

    async def set_cost_inputs(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        workflow_id: str,
        estimated_minutes: Optional[int],
        runs_per_month: Optional[int],
        actor_user_id: uuid.UUID,
    ) -> LLCRoleWorkflow:
        """Record how long this step takes and how often it runs (#14598).

        Same admin gate as :meth:`attach`: these numbers feed a cost figure the
        company is asked to trust, so who may change them is the same question
        as who may change what the role runs.

        ``None`` is a meaningful value here and clears the field back to *not
        recorded* — it is not "leave unchanged". A partial update idiom would
        make it impossible to un-record a number someone entered by mistake,
        and a wrong measurement is worse than an absent one because it is
        silently summed.
        """
        if estimated_minutes is not None and estimated_minutes < 0:
            raise CompanyOsError("estimated_minutes cannot be negative")
        if runs_per_month is not None and runs_per_month < 0:
            raise CompanyOsError("runs_per_month cannot be negative")

        await require_company_admin(session, company_id, actor_user_id)
        attachment = await self.get(session, company_id, role_id, workflow_id)
        if attachment is None:
            raise CompanyOsError(f"workflow {workflow_id!r} is not attached to role {role_id}")

        attachment.estimated_minutes = estimated_minutes
        attachment.runs_per_month = runs_per_month
        await session.flush()
        await self._record(
            session,
            attachment,
            "cost_inputs_set",
            actor_user_id,
            {
                "role_id": str(role_id),
                "workflow_id": workflow_id,
                "estimated_minutes": estimated_minutes,
                "runs_per_month": runs_per_month,
            },
        )
        return attachment

    async def list_for_role(
        self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID
    ) -> List[LLCRoleWorkflow]:
        """Workflows this role carries — independent of who currently holds it."""
        result = await session.execute(
            select(LLCRoleWorkflow)
            .where(
                LLCRoleWorkflow.company_id == company_id,
                LLCRoleWorkflow.role_id == role_id,
            )
            .order_by(LLCRoleWorkflow.workflow_id)
        )
        return list(result.scalars().all())

    async def roles_for_workflow(self, session: AsyncSession, company_id: uuid.UUID, workflow_id: str) -> List[Role]:
        """Which roles run this workflow — the reverse lookup an audit needs."""
        result = await session.execute(
            select(Role)
            .join(LLCRoleWorkflow, LLCRoleWorkflow.role_id == Role.id)
            .where(
                Role.org_id == company_id,
                LLCRoleWorkflow.company_id == company_id,
                LLCRoleWorkflow.workflow_id == workflow_id,
            )
            .order_by(Role.name)
        )
        return list(result.scalars().all())
