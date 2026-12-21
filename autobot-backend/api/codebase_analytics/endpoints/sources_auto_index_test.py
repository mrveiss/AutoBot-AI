# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for auto-index-on-registration for local sources (Issue #12364).

GitHub sources already auto-index on creation (create_github_source ->
auto_sync=True -> _do_sync -> _trigger_indexing). Local sources had no
equivalent: registering one left the indexed-store panels blank ("Run
indexing first") until someone manually called POST /sources/{id}/sync.
These tests assert local-source creation now triggers indexing itself
whenever the given path actually exists.
"""

from unittest.mock import AsyncMock, patch

from api.codebase_analytics.endpoints import sources as sources_ep
from api.codebase_analytics.source_models import CodeSource, SourceStatus
from api.knowledge_code_indexing import trigger_code_graph_index


class TestAutoIndexLocalSource:
    async def test_valid_local_path_triggers_indexing(self, tmp_path):
        clone_dir = tmp_path / "local_repo"
        clone_dir.mkdir()
        source = CodeSource(name="local-proj", source_type="local", clone_path=str(clone_dir))

        with (
            patch.object(sources_ep, "save_source", AsyncMock()) as save_mock,
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger_mock,
        ):
            await sources_ep._auto_index_local_source(source)

        trigger_mock.assert_awaited_once_with(source)
        assert source.status == SourceStatus.READY
        assert source.last_synced is not None
        save_mock.assert_awaited_once()

    async def test_nonexistent_path_is_a_noop(self, tmp_path):
        source = CodeSource(name="local-proj", source_type="local", clone_path=str(tmp_path / "does-not-exist"))

        with (
            patch.object(sources_ep, "save_source", AsyncMock()) as save_mock,
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger_mock,
        ):
            await sources_ep._auto_index_local_source(source)

        trigger_mock.assert_not_called()
        save_mock.assert_not_called()

    async def test_github_source_is_a_noop(self, tmp_path):
        clone_dir = tmp_path / "gh_repo"
        clone_dir.mkdir()
        source = CodeSource(name="gh-proj", source_type="github", repo="org/repo", clone_path=str(clone_dir))

        with (
            patch.object(sources_ep, "save_source", AsyncMock()) as save_mock,
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger_mock,
        ):
            await sources_ep._auto_index_local_source(source)

        trigger_mock.assert_not_called()
        save_mock.assert_not_called()

    async def test_missing_clone_path_is_a_noop(self):
        source = CodeSource(name="local-proj", source_type="local", clone_path=None)

        with (
            patch.object(sources_ep, "save_source", AsyncMock()) as save_mock,
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger_mock,
        ):
            await sources_ep._auto_index_local_source(source)

        trigger_mock.assert_not_called()
        save_mock.assert_not_called()

    async def test_create_code_source_wires_auto_index_for_local(self, tmp_path):
        """End-to-end through create_code_source: registering a local source
        with a real, existing path triggers indexing without a separate
        manual sync call."""
        from api.codebase_analytics.source_models import CodeSourceCreateRequest

        clone_dir = tmp_path / "repo"
        clone_dir.mkdir()
        request = CodeSourceCreateRequest(name="proj", source_type="local", repo=str(clone_dir))

        with (
            patch("auth_middleware.get_current_user", AsyncMock(return_value={"id": "alice"})),
            patch.object(sources_ep, "save_source", AsyncMock()),
            patch.object(sources_ep, "_trigger_indexing", AsyncMock()) as trigger_mock,
        ):
            response = await sources_ep.create_code_source(request, http_request=object())

        assert response.status_code == 201
        trigger_mock.assert_awaited_once()


class TestCodeGraphIndexAfterSync:
    """#21010: a sync or clone starts the per-source code-graph index, or /impact stays indexed:false."""

    async def test_graph_index_is_queued_for_that_source(self, tmp_path):
        source = CodeSource(name="p", source_type="local", clone_path=str(tmp_path))
        queue = AsyncMock(return_value="task-1")
        with patch("api.knowledge_code_indexing.queue_code_index", queue):
            await trigger_code_graph_index(source.id, source.clone_path)
        queue.assert_awaited_once_with(source.id, str(tmp_path), trigger="post-sync")

    async def test_a_queue_failure_is_logged_not_raised(self, tmp_path):
        source = CodeSource(name="p", source_type="local", clone_path=str(tmp_path))
        with patch("api.knowledge_code_indexing.queue_code_index", AsyncMock(side_effect=RuntimeError("down"))):
            await trigger_code_graph_index(source.id, source.clone_path)

    async def test_trigger_indexing_starts_it_even_when_the_scanner_queue_fails(self, tmp_path):
        """The scanner admission failing never skips the graph build; the graph claim dedups inside the queue."""
        source = CodeSource(name="p", source_type="local", clone_path=str(tmp_path))
        admit = AsyncMock(side_effect=RuntimeError("lock"))
        queue = AsyncMock(return_value="task-1")
        with (
            patch.object(sources_ep, "_start_or_queue_indexing", admit),
            patch("api.knowledge_code_indexing.queue_code_index", queue),
        ):
            resolved = await sources_ep._trigger_indexing(source)
        admit.assert_awaited_once()
        queue.assert_awaited_once_with(source.id, source.clone_path, trigger="post-sync")
        assert resolved is False

    async def test_an_unresolved_admission_is_reported_so_the_one_shot_marker_can_clear(self, tmp_path):
        source = CodeSource(name="p", source_type="local", clone_path=str(tmp_path))
        for status, expected in (("contended", False), ("queued", True), ("already_running", True), ("started", True)):
            with (
                patch.object(sources_ep, "_start_or_queue_indexing", AsyncMock(return_value={"status": status})),
                patch.object(sources_ep, "trigger_code_graph_index", AsyncMock()),
            ):
                assert await sources_ep._trigger_indexing(source) is expected
