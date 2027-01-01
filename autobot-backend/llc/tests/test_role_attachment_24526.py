# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tools, workflows and credentials attach to a role under one permission rule (#24526)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from llc.services.authz import NotAuthorisedError
from llc.services.role_credential import RoleCredentialService
from llc.services.role_tool import RoleToolService
from llc.services.role_workflow import RoleWorkflowService

_ADMIN_CHECK = "llc.services.role_attachment.require_company_admin"
_ROLE_CHECK = "llc.services.role_attachment.ensure_role_in_company"

_KINDS = [
    (RoleToolService, "tool_name", "a-tool"),
    (RoleWorkflowService, "workflow_id", "a-workflow"),
    (RoleCredentialService, "secret_id", uuid.UUID(int=7)),
]
_IDS = ["tool", "workflow", "credential"]


@pytest.mark.parametrize(("service", "key", "value"), _KINDS, ids=_IDS)
async def test_attach_and_detach_need_a_company_admin(service, key, value):
    session = MagicMock(spec=AsyncSession)
    company, role, actor = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with patch(_ADMIN_CHECK, AsyncMock(side_effect=NotAuthorisedError("no"))):
        with pytest.raises(NotAuthorisedError):
            await service().attach(session, company_id=company, role_id=role, actor_user_id=actor, **{key: value})
        with pytest.raises(NotAuthorisedError):
            await service().detach(session, company, role, value, actor_user_id=actor)

    session.execute.assert_not_awaited()
    session.add.assert_not_called()


@pytest.mark.parametrize(("service", "key", "value"), _KINDS, ids=_IDS)
async def test_an_attachment_already_there_is_refused(service, key, value):
    session = MagicMock(spec=AsyncSession)
    with patch.object(service, "get", AsyncMock(return_value=object())):
        with pytest.raises(ValueError, match="is already attached to role"):
            await service()._add(session, uuid.uuid4(), uuid.uuid4(), value, uuid.uuid4())

    session.add.assert_not_called()


@pytest.mark.parametrize(("service", "key", "value"), _KINDS, ids=_IDS)
async def test_a_detach_is_logged_under_its_own_kind(service, key, value):
    session = MagicMock(spec=AsyncSession)
    result = MagicMock(rowcount=1)
    session.execute.return_value = result
    log = MagicMock(record=AsyncMock())
    with patch(_ADMIN_CHECK, AsyncMock()), patch(_ROLE_CHECK, AsyncMock()):
        detached = await service(activity_log=log).detach(
            session, uuid.uuid4(), uuid.uuid4(), value, actor_user_id=uuid.uuid4()
        )

    assert detached is True
    event = log.record.await_args.kwargs
    assert (event["event_type"], event["entity_type"]) == (f"{service.kind}.detached", f"llc_{service.kind}")
    assert event["after"][key] == str(value)
