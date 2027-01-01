# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the role attachment services share: tools, workflows and credential references (#24526).

The one permission rule lives here: attaching and detaching both need a company admin.
A subclass names its model and key column and adds the checks of its own kind.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.activity import ActorType
from ._role_guard import ensure_role_in_company
from .authz import require_company_admin
from .base import LLCServiceBase
from .company_os.errors import CompanyOsError


class RoleAttachmentService(LLCServiceBase):
    """Company-scoped attachment of one kind of thing to roles."""

    model: Any  # the attachment table's model
    key: str  # the column that names what is attached
    kind: str  # "role_tool", ...: the activity-log event and entity name
    noun: str  # what is attached, as a refusal names it

    async def _record(
        self,
        session: AsyncSession,
        attachment: Any,
        action: str,
        actor: Optional[uuid.UUID],
        after: Optional[Dict[str, Any]],
    ) -> None:
        """Emit one activity-log event in the caller's transaction."""
        await self.activity_log.record(
            session=session,
            company_id=str(attachment.company_id),
            actor_type=ActorType.USER if actor else ActorType.SYSTEM,
            actor_id=str(actor) if actor else None,
            event_type=f"{self.kind}.{action}",
            entity_type=f"llc_{self.kind}",
            entity_id=str(attachment.id),
            # Ids and names only: never a secret's value or name.
            after=after,
        )

    async def _admit(
        self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID, actor_user_id: uuid.UUID
    ) -> None:
        """A company admin, and a role of this company (#18557)."""
        await require_company_admin(session, company_id, actor_user_id)
        await ensure_role_in_company(session, company_id, role_id)

    def _matching(self, company_id: uuid.UUID, role_id: uuid.UUID, value: Any) -> tuple:
        """The conditions that name one attachment."""
        return (
            self.model.company_id == company_id,
            self.model.role_id == role_id,
            getattr(self.model, self.key) == value,
        )

    async def get(self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID, value: Any) -> Any:
        """The attachment of *value* to the role, or None."""
        result = await session.execute(select(self.model).where(*self._matching(company_id, role_id, value)))
        return result.scalar_one_or_none()

    async def _add(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        value: Any,
        actor_user_id: uuid.UUID,
    ) -> Any:
        """Store a new attachment and log it; refused when it is already there."""
        if await self.get(session, company_id, role_id, value) is not None:
            shown = repr(value) if isinstance(value, str) else value
            raise CompanyOsError(f"{self.noun} {shown} is already attached to role {role_id}")

        attachment = self.model(company_id=company_id, role_id=role_id, **{self.key: value})
        session.add(attachment)
        await session.flush()
        await self._record(
            session, attachment, "attached", actor_user_id, {"role_id": str(role_id), self.key: str(value)}
        )
        return attachment

    async def detach(
        self,
        session: AsyncSession,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        value: Any,
        *,
        actor_user_id: uuid.UUID,
    ) -> bool:
        """Remove an attachment. Returns True when a row was actually removed.

        Unlike ending a tenure, this deletes the row: an attachment is a statement about the
        present, and the activity log carries its history. What is attached is not validated
        again, so a tool that has since been unregistered can still be detached.
        """
        await require_company_admin(session, company_id, actor_user_id)
        attachment = await self.get(session, company_id, role_id, value)
        result = await session.execute(sa_delete(self.model).where(*self._matching(company_id, role_id, value)))
        detached = bool(result.rowcount)
        if detached and attachment is not None:
            await self._record(
                session, attachment, "detached", actor_user_id, {"role_id": str(role_id), self.key: str(value)}
            )
        return detached
