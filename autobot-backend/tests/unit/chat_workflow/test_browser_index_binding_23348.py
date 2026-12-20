# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Index-addressed browser actions are bound to the element's role and name (#23348).

A number is a position, not an element. The binding params are required by the tool schemas, so a call without
them never reaches the worker, and they are shown params, so the approval fingerprint changes when they do.
The worker's refusal (reordered page, role or name mismatch) is tested in
``autobot-browser-worker/tests/element-index.test.js``.
"""

import pytest
from pydantic import ValidationError

from api.schemas_system import (
    BrowserClickIndexRequest,
    BrowserFillIndexRequest,
    BrowserHoverIndexRequest,
    BrowserSelectIndexRequest,
)
from chat_workflow.tool_handler import _BUILTIN_TOOL_SCHEMAS, validate_tool_arguments
from services.ai_line_enforcement import shown_call_fingerprint

_BOUND = {"index": 3, "role": "button", "name": "Submit", "expected_element_count": 12}
_EXTRA = {"click_index": {}, "fill_index": {"value": "x"}, "select_index": {"value": "x"}, "hover_index": {}}


def _call(tool: str, **overrides) -> dict:
    params = {**_BOUND, **_EXTRA[tool], **overrides}
    return {k: v for k, v in params.items() if v is not None}


@pytest.mark.parametrize("tool", sorted(_EXTRA))
def test_a_fully_bound_call_validates(tool: str) -> None:
    assert validate_tool_arguments(tool, _call(tool), _BUILTIN_TOOL_SCHEMAS[tool]) is None


@pytest.mark.parametrize("missing", ["role", "name", "expected_element_count"])
@pytest.mark.parametrize("tool", sorted(_EXTRA))
def test_schema_rejects_a_call_missing_a_binding_param(tool: str, missing: str) -> None:
    error = validate_tool_arguments(tool, _call(tool, **{missing: None}), _BUILTIN_TOOL_SCHEMAS[tool])

    assert error is not None and error["schema_validation_failed"] is True
    assert missing in error["error"]


@pytest.mark.parametrize("field", ["role", "name"])
def test_schema_rejects_an_empty_role_or_name(field: str) -> None:
    schema = _BUILTIN_TOOL_SCHEMAS["click_index"]
    error = validate_tool_arguments("click_index", _call("click_index", **{field: ""}), schema)

    assert error is not None


@pytest.mark.parametrize("field", ["role", "name", "expected_element_count"])
def test_the_binding_params_are_declared_once_for_every_surface(field: str) -> None:
    """The chat schemas and the MCP tool list read the same declaration."""
    from api.browser_mcp import _get_indexed_interaction_tools

    for mcp_tool in _get_indexed_interaction_tools():
        if mcp_tool.name.endswith("_index"):
            assert field in mcp_tool.input_schema["required"]
            chat_schema = _BUILTIN_TOOL_SCHEMAS[mcp_tool.name]
            assert mcp_tool.input_schema["properties"][field] == chat_schema["properties"][field]


@pytest.mark.parametrize(
    "model, extra",
    [
        (BrowserClickIndexRequest, {}),
        (BrowserFillIndexRequest, {"value": "x"}),
        (BrowserSelectIndexRequest, {"value": "x"}),
        (BrowserHoverIndexRequest, {}),
    ],
)
@pytest.mark.parametrize("missing", ["role", "name", "expected_element_count"])
def test_request_models_reject_a_call_missing_a_binding_param(model, extra, missing: str) -> None:
    body = {**_BOUND, **extra}
    model(**body)  # complete body is accepted
    del body[missing]

    with pytest.raises(ValidationError):
        model(**body)


@pytest.mark.parametrize("field, other", [("role", "link"), ("name", "Delete account"), ("expected_element_count", 13)])
def test_the_fingerprint_changes_when_the_bound_element_changes(field: str, other) -> None:
    approved = shown_call_fingerprint("click_index", _call("click_index"))

    assert shown_call_fingerprint("click_index", _call("click_index")) == approved
    assert shown_call_fingerprint("click_index", _call("click_index", **{field: other})) != approved
