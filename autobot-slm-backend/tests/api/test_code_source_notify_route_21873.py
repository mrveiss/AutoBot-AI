# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21873: ``notify_new_commit`` itself refuses an unknown role, and records nothing."""

from unittest.mock import AsyncMock, MagicMock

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

    with pytest.raises(HTTPException) as refused:
        await code_source.notify_new_commit(notification, db)

    assert refused.value.status_code == 422
    assert source.last_known_commit == "before"
    db.commit.assert_not_awaited()
