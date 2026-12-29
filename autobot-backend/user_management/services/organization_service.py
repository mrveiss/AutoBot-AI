# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concrete Organization Service — implementation lives in autobot_shared (#12647).

`organization_service.py` was byte-identical across both backends (545 lines),
but it could not simply be relocated the way `team_service.py` was (#13164):
it queries the **concrete** `Organization` and `User` models, and those stay
backend-local under the abstract-core decision on #12645/#12647.

Per the owner's decision the canonical service takes those classes by
injection, so all this module does is bind them. Every existing
`from user_management.services.organization_service import ...` importer keeps
working unchanged — including the error classes, which are re-exported here.
"""

import uuid

from autobot_shared.user_management import organization_service as shared_organization_service
from autobot_shared.user_management.organization_service import (  # noqa: F401
    DuplicateOrganizationError,
    OrganizationDeletionRefusedError,
    OrganizationLimitError,
    OrganizationNotFoundError,
    OrganizationServiceError,
)
from module_connections import ORGANIZATION_DELETION, connections
from user_management.models import Organization, User


class OrganizationService(shared_organization_service.OrganizationService):
    """This backend's Organization service, bound to its concrete models."""

    organization_model = Organization
    user_model = User

    async def before_deletion(self, org_id: uuid.UUID) -> None:
        """The installed package's part (#24103). With none installed there is nothing to do, but one that is there
        and cannot be loaded refuses the deletion."""
        if not connections.declared(ORGANIZATION_DELETION):
            return
        package_part = connections.provider(ORGANIZATION_DELETION)
        if package_part is None:
            raise OrganizationDeletionRefusedError(f"{ORGANIZATION_DELETION} cannot be loaded")
        actor = str(self.context.user_id) if self.context.user_id else None
        await package_part(self.session, org_id, actor)


__all__ = [
    "OrganizationService",
    "OrganizationServiceError",
    "OrganizationNotFoundError",
    "DuplicateOrganizationError",
    "OrganizationDeletionRefusedError",
    "OrganizationLimitError",
]
