# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for Pydantic schema self-correction retry loop (Issue #4522).

Covers:
- validate_tool_arguments() returns None for valid arguments
- Returns structured error dict for missing required field
- Returns structured error dict for wrong-type argument
- _format_schema_validation_errors() produces human-readable hint string
- _try_mcp_dispatch() returns schema-error WorkflowMessage on bad args
- _try_mcp_dispatch() respects max_schema_retries limit in retries_left
- Bad (invalid) JSON Schemas are handled gracefully (log warning, continue)
"""

from __future__ import annotations

from collections import deque
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# The real modules: nothing here replaces a sys.modules entry or a package attribute (#13224).
import services.mcp_dispatch  # noqa: F401 -- binds the attribute patch() resolves below
from chat_workflow.tool_handler import (
    _DEFAULT_SCHEMA_RETRIES,
    _format_schema_validation_errors,
    _try_mcp_dispatch,
    validate_tool_arguments,
)

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

_SIMPLE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "limit": {"type": "integer"},
    },
    "required": ["query"],
}


def _fake_validation_error(path: list, message: str):
    """Return a minimal jsonschema.ValidationError-like object."""
    err = MagicMock()
    err.absolute_path = deque(path)
    err.message = message
    return err


# ---------------------------------------------------------------------------
# validate_tool_arguments()
# ---------------------------------------------------------------------------


class TestValidateToolArguments:
    """Tests for validate_tool_arguments()."""

    def test_returns_none_for_valid_arguments(self):
        """Valid arguments matching the schema must return None (no error)."""
        result = validate_tool_arguments("my_tool", {"query": "hello"}, _SIMPLE_SCHEMA)
        assert result is None

    def test_returns_none_for_all_fields_provided(self):
        """All fields provided (including optional) still returns None."""
        result = validate_tool_arguments("my_tool", {"query": "hello", "limit": 10}, _SIMPLE_SCHEMA)
        assert result is None

    def test_returns_error_for_missing_required_field(self):
        """Missing required field must produce a structured error dict."""
        result = validate_tool_arguments("my_tool", {}, _SIMPLE_SCHEMA)

        assert result is not None
        assert result["schema_validation_failed"] is True
        assert result["tool"] == "my_tool"
        assert "error" in result
        assert "Tool argument validation failed" in result["error"]

    def test_returns_error_for_wrong_type(self):
        """Wrong field type must produce a structured error dict."""
        result = validate_tool_arguments("my_tool", {"query": "ok", "limit": "not-an-int"}, _SIMPLE_SCHEMA)

        assert result is not None
        assert result["schema_validation_failed"] is True
        assert "limit" in result["error"]

    def test_invalid_schema_returns_none_gracefully(self):
        """A broken/invalid JSON Schema must not raise — returns None."""
        bad_schema = {"type": "object", "$ref": "#/broken/ref/path"}
        result = validate_tool_arguments("my_tool", {"query": "hi"}, bad_schema)
        assert result is None

    def test_empty_schema_passes_through(self):
        """An empty schema dict has no constraints — returns None."""
        result = validate_tool_arguments("my_tool", {"anything": True}, {})
        assert result is None

    def test_error_dict_contains_tool_name(self):
        """Error dict must include the tool name for downstream context."""
        result = validate_tool_arguments("search_tool", {}, _SIMPLE_SCHEMA)
        assert result is not None
        assert result["tool"] == "search_tool"


# ---------------------------------------------------------------------------
# _format_schema_validation_errors()
# ---------------------------------------------------------------------------


class TestFormatSchemaValidationErrors:
    """Tests for _format_schema_validation_errors()."""

    def test_single_field_error_formatted(self):
        """Single field-level error should appear with field path and message."""
        errors = [_fake_validation_error(["query"], "'query' is a required property")]
        result = _format_schema_validation_errors(errors)

        assert "Tool argument validation failed:" in result
        assert "query" in result
        assert "'query' is a required property" in result

    def test_root_level_error_uses_root_label(self):
        """Errors with no path should show '<root>' as the field label."""
        errors = [_fake_validation_error([], "value is not of type 'object'")]
        result = _format_schema_validation_errors(errors)

        assert "<root>" in result

    def test_multiple_errors_all_present(self):
        """All errors in the list must appear in the output."""
        errors = [
            _fake_validation_error(["field_a"], "error in field_a"),
            _fake_validation_error(["field_b"], "error in field_b"),
        ]
        result = _format_schema_validation_errors(errors)

        assert "field_a" in result
        assert "field_b" in result
        assert "error in field_a" in result
        assert "error in field_b" in result

    def test_nested_path_joined_with_dots(self):
        """Nested paths must be joined with '.' separators."""
        errors = [_fake_validation_error(["props", "nested", "key"], "bad value")]
        result = _format_schema_validation_errors(errors)

        assert "props.nested.key" in result

    def test_output_starts_with_header(self):
        """Output always starts with 'Tool argument validation failed:'."""
        errors = [_fake_validation_error(["x"], "some error")]
        result = _format_schema_validation_errors(errors)
        assert result.startswith("Tool argument validation failed:")


# ---------------------------------------------------------------------------
# _try_mcp_dispatch() — schema self-correction retry behaviour
# ---------------------------------------------------------------------------

_TH_MODULE = "chat_workflow.tool_handler"
# get_mcp_dispatcher is imported lazily inside _try_mcp_dispatch, so we must
# patch it on the services.mcp_dispatch module rather than on tool_handler.
_MCP_DISPATCH_MODULE = "services.mcp_dispatch"


@pytest.fixture(autouse=True)
def _line_one_for_schema_tests():
    """These tests are about schema retry; the AI-line decision has its own suite (#18430)."""
    with patch.dict(_try_mcp_dispatch.__globals__, {"enforce_ai_line": AsyncMock(return_value=None)}):
        yield


class TestTryMcpDispatchSchemaRetry:
    """Tests for the schema retry loop inside _try_mcp_dispatch()."""

    def _make_dispatcher(self, tool_name: str, schema: dict):
        """Return a mock MCP dispatcher with a single registered tool."""
        tool_meta = {"name": tool_name, "input_schema": schema}
        dispatcher = MagicMock()
        dispatcher._cache_loaded = True
        dispatcher.ensure_loaded = AsyncMock()
        dispatcher.find_tool = MagicMock(return_value=tool_meta)
        dispatcher.dispatch = AsyncMock(return_value={"success": True, "result": "ok", "bridge": "test"})
        return dispatcher

    @pytest.mark.asyncio
    async def test_valid_args_dispatches_successfully(self):
        """Valid arguments skip the schema-error path and dispatch normally."""
        dispatcher = self._make_dispatcher("search", _SIMPLE_SCHEMA)

        with (
            patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher),
            patch(
                f"{_TH_MODULE}._emit_before_tool_execute",
                new=AsyncMock(return_value=True),
            ),
            patch(
                f"{_TH_MODULE}._emit_after_tool_execute",
                new=AsyncMock(side_effect=lambda t, r, s, m, **_kw: r),
            ),
        ):
            tool_call = {"name": "search", "arguments": {"query": "hello"}}
            result = await _try_mcp_dispatch("search", tool_call, [])

        assert result is not None
        assert result.type == "tool_result"
        dispatcher.dispatch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_args_returns_schema_error_message(self):
        """Invalid arguments return a WorkflowMessage with schema_validation_failed=True."""
        dispatcher = self._make_dispatcher("search", _SIMPLE_SCHEMA)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            tool_call = {"name": "search", "arguments": {}}  # missing "query"
            execution_results: list = []
            result = await _try_mcp_dispatch("search", tool_call, execution_results)

        assert result is not None
        assert result.metadata.get("schema_validation_failed") is True
        assert "self_correction_hint" in result.metadata
        dispatcher.dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_retries_left_decrements_per_retry_count(self):
        """retries_left should equal max_schema_retries minus _schema_retry_count."""
        dispatcher = self._make_dispatcher("search", _SIMPLE_SCHEMA)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            tool_call = {
                "name": "search",
                "arguments": {},
                "_schema_retry_count": 1,  # second attempt
            }
            result = await _try_mcp_dispatch("search", tool_call, [], max_schema_retries=3)

        assert result is not None
        assert result.metadata["retries_left"] == 2  # 3 - 1

    @pytest.mark.asyncio
    async def test_max_retries_exhausted_retries_left_zero(self):
        """When _schema_retry_count equals max_schema_retries, retries_left is 0."""
        dispatcher = self._make_dispatcher("search", _SIMPLE_SCHEMA)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            tool_call = {
                "name": "search",
                "arguments": {},
                "_schema_retry_count": 3,
            }
            result = await _try_mcp_dispatch("search", tool_call, [], max_schema_retries=3)

        assert result is not None
        assert result.metadata["retries_left"] == 0

    @pytest.mark.asyncio
    async def test_self_correction_hint_mentions_tool_name(self):
        """self_correction_hint must reference the tool name."""
        dispatcher = self._make_dispatcher("my_tool", _SIMPLE_SCHEMA)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            tool_call = {"name": "my_tool", "arguments": {}}
            result = await _try_mcp_dispatch("my_tool", tool_call, [])

        assert result is not None
        hint = result.metadata.get("self_correction_hint", "")
        assert "my_tool" in hint

    @pytest.mark.asyncio
    async def test_schema_error_appended_to_execution_results(self):
        """A schema-validation failure must be recorded in execution_results."""
        dispatcher = self._make_dispatcher("search", _SIMPLE_SCHEMA)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            tool_call = {"name": "search", "arguments": {}}
            execution_results: list = []
            await _try_mcp_dispatch("search", tool_call, execution_results)

        assert len(execution_results) == 1
        entry = execution_results[0]
        assert entry["status"] == "schema_error"
        assert entry["schema_validation_failed"] is True
        assert entry["tool"] == "search"

    @pytest.mark.asyncio
    async def test_tool_not_found_returns_none(self):
        """Unknown tool (not in registry) must return None, not raise."""
        dispatcher = MagicMock()
        dispatcher._cache_loaded = True
        dispatcher.ensure_loaded = AsyncMock()
        dispatcher.find_tool = MagicMock(return_value=None)

        with patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher):
            result = await _try_mcp_dispatch("unknown_tool", {"arguments": {}}, [])

        assert result is None

    @pytest.mark.asyncio
    async def test_tool_without_input_schema_skips_validation(self):
        """Tools registered without an input_schema bypass validation entirely."""
        tool_meta = {"name": "no_schema_tool"}  # no "input_schema" key
        dispatcher = MagicMock()
        dispatcher._cache_loaded = True
        dispatcher.ensure_loaded = AsyncMock()
        dispatcher.find_tool = MagicMock(return_value=tool_meta)
        dispatcher.dispatch = AsyncMock(return_value={"success": True, "result": "ok", "bridge": "b"})

        with (
            patch(f"{_MCP_DISPATCH_MODULE}.get_mcp_dispatcher", return_value=dispatcher),
            patch(
                f"{_TH_MODULE}._emit_before_tool_execute",
                new=AsyncMock(return_value=True),
            ),
            patch(
                f"{_TH_MODULE}._emit_after_tool_execute",
                new=AsyncMock(side_effect=lambda t, r, s, m, **_kw: r),
            ),
        ):
            result = await _try_mcp_dispatch("no_schema_tool", {"arguments": {}}, [])

        assert result is not None
        dispatcher.dispatch.assert_awaited_once()

    def test_default_schema_retries_constant(self):
        """_DEFAULT_SCHEMA_RETRIES must equal 3 as specified in #4482."""
        assert _DEFAULT_SCHEMA_RETRIES == 3
