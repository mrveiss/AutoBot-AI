# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24337: the sync history carries the warnings of a run, as it carries its errors."""

from __future__ import annotations

from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_connectors as mod
from autobot_shared.time_utils import now_utc
from knowledge.connectors.models import SyncResult
from knowledge.schemas import ConnectorHistoryResponse


async def _history_entry(**outcome) -> dict:
    """The entry that one background run of a connector leaves behind."""
    started = now_utc()
    run = SyncResult(connector_id="c1", started_at=started, completed_at=started, **outcome)
    patches = {
        "_load_connector": AsyncMock(return_value=MagicMock(connector_type="web_crawler")),
        "_cfg_with_credentials": AsyncMock(),
        "_load_or_create_instance": AsyncMock(return_value=MagicMock(sync=AsyncMock(return_value=run))),
        "drop_if_deleted": AsyncMock(return_value=False),
        "record_last_sync": AsyncMock(return_value=True),
        "_append_history": AsyncMock(),
    }
    lease = patch("api._connector_sync_claim.connector_write_lease", lambda _connector_id: nullcontext())
    with patch.multiple(mod, **patches), lease:
        await mod._run_sync_background.__wrapped__("c1", False)
    return patches["_append_history"].await_args.args[1]


@pytest.mark.parametrize(
    "warnings, errors", [(["The title is empty"], []), ([], ["a page"])], ids=["warned", "contrast-error"]
)
async def test_an_entry_holds_the_warnings_and_the_errors_apart(warnings, errors) -> None:
    status = "partial" if errors else "success"

    entry = await _history_entry(status=status, warnings=warnings, errors=errors)

    served = ConnectorHistoryResponse(connector_id="c1", history=[entry], total=1).history[0]
    assert (served.status, served.warnings, served.errors) == (status, warnings, errors)


def test_an_entry_stored_without_warnings_still_loads() -> None:
    old = {"connector_id": "c1", "started_at": "2026-12-01T00:00:00+00:00", "status": "success", "errors": []}

    assert ConnectorHistoryResponse(connector_id="c1", history=[old], total=1).history[0].warnings is None
