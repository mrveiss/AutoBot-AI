# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The documentation index task ends as completed only when every document was stored (#24613)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import knowledge_population as pop
from services.knowledge import doc_indexer
from services.knowledge.doc_indexer import IndexResult
from services.knowledge.task_status_manager import TaskStatusManager


@pytest.fixture
def manager(monkeypatch) -> dict[str, AsyncMock]:
    calls = {name: AsyncMock() for name in ("update_task", "complete_task", "fail_task")}
    for name, call in calls.items():
        monkeypatch.setattr(TaskStatusManager, name, call)
    return calls


async def _run(monkeypatch, result: IndexResult) -> None:
    indexer = MagicMock(initialize=AsyncMock(return_value=True), index_all=AsyncMock(return_value=result))
    monkeypatch.setattr(doc_indexer, "get_doc_indexer_service", lambda: indexer)
    await pop._index_autobot_docs_background("task-1", False)


@pytest.mark.parametrize(
    "result",
    [
        IndexResult(failed=3, errors=["hash file not written"]),
        IndexResult(success=2, failed=1),
        IndexResult(errors=["x"]),
    ],
    ids=["nothing-stored", "one-failed", "refused"],
)
async def test_an_incomplete_run_fails_the_task(manager, monkeypatch, result: IndexResult) -> None:
    await _run(monkeypatch, result)

    message = pop._DOC_INDEX_INCOMPLETE % (result.success, result.failed)
    manager["fail_task"].assert_awaited_once_with(task_id="task-1", error_message=message)
    manager["complete_task"].assert_not_awaited()


async def test_a_complete_run_completes_the_task(manager, monkeypatch) -> None:
    await _run(monkeypatch, IndexResult(success=2, skipped=1))

    manager["complete_task"].assert_awaited_once()
    manager["fail_task"].assert_not_awaited()
