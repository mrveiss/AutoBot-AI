# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21873: ``notify_new_commit`` itself refuses an unknown role, and records nothing."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import code_source


@pytest.mark.asyncio
async def test_the_route_refuses_an_unknown_role_and_records_nothing() -> None:
    source = MagicMock(last_known_commit="before")
    found_source, known_roles = MagicMock(), MagicMock()
    found_source.scalar_one_or_none.return_value = source
    known_roles.scalars.return_value.all.return_value = []
    db = MagicMock(execute=AsyncMock(side_effect=[found_source, known_roles]), commit=AsyncMock())
    notification = code_source.CodeNotification(node_id="n", commit="a" * 40, changed_roles=["nothing"])
    route, roles_check = code_source.notify_new_commit, code_source.reject_unknown_roles

    # Both modules bound ``select`` when they were first imported: the conftest's sqlalchemy stub or the real one,
    # depending on who imported them. Replaced in both, so that the mock rows are all the database there is.
    with patch.dict(route.__globals__, select=MagicMock()), patch.dict(roles_check.__globals__, select=MagicMock()):
        with pytest.raises(HTTPException) as refused:
            await route(notification, db)

    assert refused.value.status_code == 422
    assert source.last_known_commit == "before"
    db.commit.assert_not_awaited()
