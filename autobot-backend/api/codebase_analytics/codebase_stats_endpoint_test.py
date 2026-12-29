# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for codebase stats endpoint (Issue #540)

Tests the following functionality:
- Active indexing task detection
- Stale task timeout handling
- Stats endpoint responses during various states
- Thread-safe access to indexing_tasks
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.status_enums import Severity


class TestActiveTask:
    """``/stats`` shows a job as indexing only when the shared reader says it runs (#18764)."""

    def test_a_running_job_is_shown_with_its_progress(self):
        from api.codebase_analytics.endpoints.stats import _active_task

        job = {"has_active_job": True, "status": "running", "task_id": "t", "progress": {"current": 50}}
        assert _active_task(job)["progress"] == {"current": 50}

    @pytest.mark.parametrize(
        "job",
        [
            {"has_active_job": False, "status": "idle"},
            {"has_active_job": True, "status": "queued"},
            {"has_active_job": True, "status": "failed"},
            {"has_active_job": False, "status": "running"},
        ],
    )
    def test_anything_else_is_not_indexing(self, job):
        from api.codebase_analytics.endpoints.stats import _active_task

        assert _active_task(job) is None


class TestParseStatsMetadata:
    """Tests for _parse_stats_metadata function."""

    def test_parses_numeric_fields(self):
        """Should parse all numeric fields correctly."""
        from api.codebase_analytics.endpoints.stats import _parse_stats_metadata

        metadata = {
            "total_files": "100",
            "python_files": "50",
            "total_lines": "10000",
            "total_functions": "200",
            "total_classes": "30",
        }
        result = _parse_stats_metadata(metadata)

        assert result["total_files"] == 100
        assert result["python_files"] == 50
        assert result["total_lines"] == 10000
        assert result["total_functions"] == 200
        assert result["total_classes"] == 30

    def test_parses_float_fields(self):
        """Should parse average_file_size as float."""
        from api.codebase_analytics.endpoints.stats import _parse_stats_metadata

        metadata = {"average_file_size": "123.45"}
        result = _parse_stats_metadata(metadata)

        assert result["average_file_size"] == 123.45

    def test_parses_json_category_fields(self):
        """Should parse JSON-encoded category fields."""
        import json

        from api.codebase_analytics.endpoints.stats import _parse_stats_metadata

        metadata = {
            "lines_by_category": json.dumps({"code": 8000, "docs": 2000}),
            "files_by_category": json.dumps({"code": 80, "docs": 20}),
        }
        result = _parse_stats_metadata(metadata)

        assert result["lines_by_category"]["code"] == 8000
        assert result["files_by_category"]["docs"] == 20

    def test_handles_dict_category_fields(self):
        """Should handle category fields that are already dicts."""
        from api.codebase_analytics.endpoints.stats import _parse_stats_metadata

        metadata = {
            "lines_by_category": {"code": 5000},
        }
        result = _parse_stats_metadata(metadata)

        assert result["lines_by_category"]["code"] == 5000

    def test_parses_ratio_strings(self):
        """Should preserve ratio strings as-is."""
        from api.codebase_analytics.endpoints.stats import _parse_stats_metadata

        metadata = {
            "comment_ratio": "15.5%",
            "docstring_ratio": "8.2%",
            "documentation_ratio": "23.7%",
        }
        result = _parse_stats_metadata(metadata)

        assert result["comment_ratio"] == "15.5%"
        assert result["docstring_ratio"] == "8.2%"
        assert result["documentation_ratio"] == "23.7%"


class TestRecreateChromaDBCollection:
    """Tests for _recreate_chromadb_collection: per-source deletion, never a drop (#1710, #23166)."""

    @pytest.mark.asyncio
    async def test_deletes_only_the_sources_documents(self):
        """A source run clears its own documents and keeps the shared collection."""
        from api.codebase_analytics.scanner import _recreate_chromadb_collection

        collection = MagicMock()
        collection.get = AsyncMock(return_value={"ids": ["a", "b"]})
        collection.delete = AsyncMock()
        mock_client = MagicMock()
        mock_client.delete_collection = AsyncMock()
        mock_client.get_or_create_collection = AsyncMock(return_value=collection)

        with patch("knowledge.backends.get_async_default_client", new=AsyncMock(return_value=mock_client)):
            result = await _recreate_chromadb_collection("test-task", source_id="src-1")

        assert result is collection
        from utils.chroma_paging import METADATA_PAGE_SIZE

        # #23426: the source's documents are read as one bounded page (limit + offset), never an unbounded get
        collection.get.assert_awaited_once_with(
            where={"source_id": "src-1"}, include=[], limit=METADATA_PAGE_SIZE, offset=0
        )
        collection.delete.assert_awaited_once_with(ids=["a", "b"])
        mock_client.delete_collection.assert_not_called()

    @pytest.mark.asyncio
    async def test_refuses_a_run_without_a_source_before_touching_the_client(self):
        """No source means no drop (#23166): the error is raised, not swallowed into a retry."""
        from api.codebase_analytics.scanner import _recreate_chromadb_collection

        client_factory = AsyncMock()
        with patch("knowledge.backends.get_async_default_client", new=client_factory):
            with pytest.raises(ValueError):
                await _recreate_chromadb_collection("test-task")

        client_factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_none_on_client_failure(self):
        """Should return None if ChromaDB client fails entirely."""
        from api.codebase_analytics.scanner import _recreate_chromadb_collection

        with patch(
            "knowledge.backends.get_async_default_client",
            new=AsyncMock(side_effect=ConnectionError("ChromaDB unavailable")),
        ):
            result = await _recreate_chromadb_collection("test-task", source_id="src-1")

        assert result is None


class TestNoDataResponse:
    """Tests for stats.py's use of the shared no_data_response helper (Issue #12705)."""

    def test_returns_json_response(self):
        """stats.py wraps the shared helper's dict in a JSONResponse."""
        from fastapi.responses import JSONResponse

        from api.analytics_shared import no_data_response

        result = JSONResponse(no_data_response("No codebase data found. Run indexing first.", stats=None))

        assert isinstance(result, JSONResponse)

    def test_default_message(self):
        """Should use stats.py's default message when none provided."""
        from fastapi.responses import JSONResponse

        from api.analytics_shared import no_data_response

        result = JSONResponse(no_data_response("No codebase data found. Run indexing first.", stats=None))
        # JSONResponse body is bytes, need to decode
        import json

        body = json.loads(result.body)

        assert body["status"] == "no_data"
        assert "Run indexing first" in body["message"]
        assert body["stats"] is None

    def test_custom_message(self):
        """Should use custom message when provided."""
        import json

        from fastapi.responses import JSONResponse

        from api.analytics_shared import no_data_response

        result = JSONResponse(no_data_response("Custom error message", stats=None))
        body = json.loads(result.body)

        assert body["message"] == "Custom error message"


class TestNormalizeHardcodeRecord:
    """Issue #5313: contract tests for /hardcodes response normalizer.

    Covers the four shape-drift cases fixed by #5290:
    1. Legacy records with `file_path` upgraded to `file`.
    2. Missing severity filled from type defaults.
    3. Explicit severity preserved.
    4. Unknown types fall back to "low".
    """

    def test_legacy_file_path_becomes_file(self):
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {
            "type": "ip",
            "value": "127.0.0.1",
            "line": 5,
            "file_path": "config.py",
        }
        normalized = _normalize_hardcode_record(record)

        assert normalized["file"] == "config.py"
        assert normalized["severity"] == "high"  # ip default

    def test_missing_severity_filled_from_type_default(self):
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {"type": "url", "value": "http://x", "line": 1, "file": "a.py"}
        normalized = _normalize_hardcode_record(record)

        assert normalized["severity"] == "medium"  # url default

    def test_explicit_severity_preserved(self):
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {
            "type": "ip",
            "value": "127.0.0.1",
            "line": 1,
            "file": "x.py",
            "severity": Severity.LOW.value,  # override default
        }
        normalized = _normalize_hardcode_record(record)

        assert normalized["severity"] == "low"

    def test_unknown_type_falls_back_to_low(self):
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {"type": "unknown_category", "value": "?", "line": 1}
        normalized = _normalize_hardcode_record(record)

        assert normalized["severity"] == "low"
        assert normalized["file"] == ""  # missing file defaults empty

    def test_canonical_record_unchanged(self):
        """Records already in canonical shape should pass through."""
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {
            "type": "port",
            "value": "8001",
            "line": 10,
            "file": "app.py",
            "severity": Severity.MEDIUM.value,
            "context": "PORT = 8001",
        }
        normalized = _normalize_hardcode_record(record)

        assert normalized == record

    def test_does_not_mutate_input(self):
        from api.codebase_analytics.endpoints.stats import _normalize_hardcode_record

        record = {"type": "ip", "value": "x", "line": 1, "file_path": "y"}
        _normalize_hardcode_record(record)

        # Original record unchanged
        assert "file" not in record
        assert record == {"type": "ip", "value": "x", "line": 1, "file_path": "y"}
