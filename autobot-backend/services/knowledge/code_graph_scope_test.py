# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place a code-graph record is tied to its registry source (#21010).

Also: a build is tied to its source's claim, so a lost claim ends it as superseded (#22435)."""

import asyncio
from unittest.mock import MagicMock

import pytest

from services.knowledge.code_graph_scope import graph_where, is_graph_record, is_scoped_record, scoped_module_path


def test_the_module_path_is_namespaced_by_source_and_stays_dotted():
    assert scoped_module_path("src-a", "services/knowledge/code_indexer.py") == "src-a:services.knowledge.code_indexer"


def test_the_same_path_in_two_sources_gives_two_ids():
    assert scoped_module_path("src-a", "pkg/a.py") != scoped_module_path("src-b", "pkg/a.py")


@pytest.mark.parametrize("bad", ["", None, "*", "a:b", "a/b", "a?b"])
def test_a_missing_or_unsafe_source_builds_no_id_and_no_filter(bad):
    with pytest.raises(ValueError):
        scoped_module_path(bad, "a.py")
    with pytest.raises(ValueError):
        graph_where(bad)


def test_every_read_filter_carries_the_source_first():
    where = graph_where("src-a", {"record_type": {"$eq": "node"}})
    assert where == {"$and": [{"source_id": {"$eq": "src-a"}}, {"record_type": {"$eq": "node"}}]}


def test_a_bare_scope_is_not_wrapped_in_a_one_operand_and():
    """ChromaDB rejects an ``$and`` of fewer than two operands, so no extra clause means the scope itself."""
    assert graph_where("src-a") == {"source_id": {"$eq": "src-a"}}


def test_legacy_rows_are_not_scoped_and_scoped_rows_are():
    assert not is_scoped_record({"record_type": "node", "node_kind": "function"})
    assert not is_scoped_record({"record_type": "graph_provenance"})
    # a pre-scoping edge's source_id is its caller node id, not a registry source
    assert not is_scoped_record({"record_type": "edge", "source_id": "pkg.b.caller"})
    assert not is_scoped_record(None)
    assert is_scoped_record({"record_type": "node", "source_id": "src-a"})
    assert is_scoped_record({"record_type": "edge", "source_id": "src-a", "caller_id": "src-a:pkg.b.caller"})
    assert is_scoped_record({"record_type": "graph_provenance", "source_id": "src-a"})


def test_graph_records_are_recognised_by_type_or_by_the_pre_record_type_node_field():
    assert is_graph_record({"record_type": "edge"})
    assert is_graph_record({"node_kind": "function"})
    assert not is_graph_record({"record_type": "something_else"})
    assert not is_graph_record(None)


async def _run_with_indexer_raising(exc: BaseException):
    """``run_code_index`` with an indexer that raises *exc*; returns (result-or-raised, fail_task mock)."""
    from unittest.mock import AsyncMock, patch

    from api.knowledge_code_indexing import run_code_index

    indexer = MagicMock()
    indexer.index_directory = AsyncMock(side_effect=exc)
    fail = AsyncMock()
    with (
        patch("api.knowledge_code_indexing._init_indexer", AsyncMock(return_value=indexer)),
        patch("services.knowledge.task_status_manager.TaskStatusManager.fail_task", fail),
    ):
        try:
            return await run_code_index("t1", "src-a", "/x", False, trigger="route"), fail
        except BaseException as raised:  # noqa: BLE001 -- the test inspects what escaped
            return raised, fail


@pytest.mark.asyncio
async def test_a_cancelled_build_records_a_terminal_status_and_still_propagates_the_cancel() -> None:
    """#22435: the keepalive cancels a build that lost its claim; the status row must not stay "running"."""
    outcome, fail = await _run_with_indexer_raising(asyncio.CancelledError())
    assert isinstance(outcome, asyncio.CancelledError)
    fail.assert_awaited_once()
    assert fail.await_args.kwargs["task_id"] == "t1"


@pytest.mark.asyncio
async def test_a_build_that_lost_its_claim_is_failed_as_superseded_not_raised() -> None:
    from services.knowledge.code_graph_records import WriteFenced

    outcome, fail = await _run_with_indexer_raising(WriteFenced("claim lost"))
    assert outcome is False
    assert "Superseded" in fail.await_args.kwargs["error_message"]


@pytest.mark.asyncio
async def test_a_failed_build_logs_its_traceback_and_gives_the_client_a_fixed_text() -> None:
    """#22621: the log names where it failed; the status row never carries the exception's own text."""
    from unittest.mock import patch

    with patch("api.knowledge_code_indexing.logger") as logger:
        outcome, fail = await _run_with_indexer_raising(RecursionError("detail of the failure"))

    assert outcome is False
    logger.exception.assert_called_once()
    assert "detail of the failure" not in fail.await_args.kwargs["error_message"]


@pytest.mark.asyncio
async def test_a_status_store_failure_does_not_mask_the_cancellation() -> None:
    from unittest.mock import AsyncMock, patch

    with patch("services.knowledge.task_status_manager.TaskStatusManager.fail_task", AsyncMock(side_effect=OSError)):
        from api.knowledge_code_indexing import _fail_quietly

        await _fail_quietly("t1", "cancelled")  # returns: the caller then re-raises its CancelledError


@pytest.mark.asyncio
async def test_the_graph_lease_raises_only_when_another_task_holds_the_claim() -> None:
    from unittest.mock import AsyncMock, patch

    from api.knowledge_code_indexing import graph_lease
    from services.knowledge.code_graph_records import WriteFenced

    lease = graph_lease("src-a", "t1")
    with patch("api.codebase_analytics.index_dedup.holds_run", AsyncMock(return_value=True)):
        await lease()
    with patch("api.codebase_analytics.index_dedup.holds_run", AsyncMock(return_value=False)):
        with pytest.raises(WriteFenced):
            await lease()


@pytest.mark.asyncio
async def test_the_completion_message_keeps_the_shape_the_frontend_reads_its_partial_state_from() -> None:
    """Contract with autobot-frontend useCodeGraphRebuild.ts (FAILED_FILES) and CodeGraphRebuild.test.ts:
    the message ends ``(N skipped, M failed)``; a change here must change that parser and its fixture."""
    import re
    from unittest.mock import AsyncMock, patch

    from api.knowledge_code_indexing import _report_success

    result = MagicMock(success=9, skipped=2, failed=3, unsupported_extensions={})
    complete = AsyncMock()
    with patch("services.knowledge.task_status_manager.TaskStatusManager.complete_task", complete):
        await _report_success("t1", "/x", result, 1.0)
    message = complete.await_args.kwargs["message"]
    assert message == "Successfully indexed 9 code nodes (2 skipped, 3 failed)"
    assert re.search(r"\((?:\d+ skipped, )?([1-9]\d*) failed\)", message)  # the frontend's FAILED_FILES, verbatim
