# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Attach and detach tools on a role (#14221 step 4).

Tools have no database table — they register in-process by name via
``autobot_shared.tool_sdk.registry``. So the authority for "is this a real tool"
is the registry, not a foreign key, and validation happens in code rather
than in the schema.

The check itself now lives in ``tool_registry_ref``, shared with
``CompanyToolService`` (#14852) so the two cannot disagree about what counts as
a real tool. It keeps the distinction that matters: an empty registry raises
:class:`ToolRegistryUnavailable`, an absent name raises ``ValueError``. Same
reasoning as the unattributed-workflow branch in step 5 — "it isn't there" and
"I can't tell" are different answers, and collapsing them turns a
startup-ordering bug into a hunt for a misspelling.
"""

from __future__ import annotations

import uuid
from typing import List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.role_tool import LLCRoleTool
from .company_os.errors import CompanyOsError
from .role_attachment import RoleAttachmentService
from .tool_registry_ref import ToolRegistryUnavailable, require_registered_tool

#: Re-exported. ``llc/api/roles.py`` imports ``ToolRegistryUnavailable`` from
#: here; the definition moved to ``tool_registry_ref`` when a second caller
#: appeared (#14852), and this keeps every existing import site working.
__all__ = ["RoleToolService", "ToolRegistryUnavailable"]


class RoleToolService(RoleAttachmentService):
    """Company-scoped attachment of tools to roles."""

    model = LLCRoleTool
    key = "tool_name"
    kind = "role_tool"
    noun = "tool"

    @staticmethod
    def _require_registered_tool(tool_name: str) -> str:
        """The tool must be registered. Returns the cleaned name.

        Delegates to ``tool_registry_ref`` so this service and
        ``CompanyToolService`` (#14852) cannot drift on what counts as a
        real tool: an overlay written for a name that can never be attached
        would be a row nothing ever reads.
        """
        return require_registered_tool(tool_name)

    async def attach(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        role_id: uuid.UUID,
        tool_name: str,
        actor_user_id: uuid.UUID,
    ) -> LLCRoleTool:
        if company_id is None or role_id is None:
            raise CompanyOsError("company_id and role_id are both required")

        await self._admit(session, company_id, role_id, actor_user_id)
        cleaned = self._require_registered_tool(tool_name)
        return await self._add(session, company_id, role_id, cleaned, actor_user_id)

    async def list_for_role(self, session: AsyncSession, company_id: uuid.UUID, role_id: uuid.UUID) -> List[str]:
        """Tool names this role carries — independent of who currently holds it."""
        result = await session.execute(
            select(LLCRoleTool.tool_name)
            .where(
                LLCRoleTool.company_id == company_id,
                LLCRoleTool.role_id == role_id,
            )
            .order_by(LLCRoleTool.tool_name)
        )
        return list(result.scalars().all())
