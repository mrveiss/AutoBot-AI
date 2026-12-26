# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dispatched tool call reaches every registered bridge's route in the shape that route declares (#18122).

The dispatcher wrapped every body in ``{"arguments": ...}``; only the Redis bridge declares that field.
"""

from __future__ import annotations

import importlib
from typing import get_origin
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute
from pydantic import BaseModel, ValidationError

from api.mcp_registry import _BRIDGE_MODULE_REGISTRY
from services.mcp_bridge_body import WRAPPED_BODY_BRIDGES
from services.mcp_dispatch import MCPDispatcher


def _tool_routes(module_path: str) -> list[APIRoute]:
    """The bridge's ``POST /mcp/<tool>`` routes: what a registry tool endpoint resolves to."""
    routes = importlib.import_module(module_path).router.routes
    return [r for r in routes if isinstance(r, APIRoute) and "POST" in r.methods and r.path.split("/")[-2] == "mcp"]


_CASES = [
    pytest.param(name, route, id=f"{name}:{route.path.split('/')[-1]}")
    for module_path, name, _endpoint, _features in _BRIDGE_MODULE_REGISTRY
    for route in _tool_routes(module_path)
    if route.dependant.body_params
]


def _dispatched(bridge: str, arguments: dict) -> dict:
    with patch.object(MCPDispatcher, "_mint_bridge_jwt", return_value=None):
        return MCPDispatcher._bridge_request_kwargs("tool", bridge, arguments, "user", None, None, False)["json"]


def test_the_cases_cover_both_shapes() -> None:
    bridges = {case.values[0] for case in _CASES}
    assert WRAPPED_BODY_BRIDGES <= bridges
    assert {"knowledge_mcp", "manual_mcp", "filesystem_mcp", "prometheus_mcp"} <= bridges


@pytest.mark.parametrize(("bridge", "route"), _CASES)
def test_a_dispatched_body_is_the_one_the_route_declares(bridge: str, route: APIRoute) -> None:
    [param] = route.dependant.body_params  # a second body parameter would need its own key
    model = param.field_info.annotation
    if get_origin(model) is dict:  # a free dict the handler reads keys from
        arguments = {"query": "x"}
        expected = {"arguments": arguments} if bridge in WRAPPED_BODY_BRIDGES else arguments
        assert _dispatched(bridge, arguments) == expected
        return

    assert issubclass(model, BaseModel)
    names = {field.alias or name for name, field in model.model_fields.items()}
    arguments = {"key": "x"} if bridge in WRAPPED_BODY_BRIDGES else {name: "x" for name in names}
    body = _dispatched(bridge, arguments)
    assert set(body) <= names, "the route's model would drop or miss what was sent"
    try:
        parsed = model.model_validate(body)
    except ValidationError as error:  # "x" is not every field's type; a field not found is the defect
        assert not [e["loc"] for e in error.errors() if e["type"] == "missing"]
    else:
        if bridge in WRAPPED_BODY_BRIDGES:
            assert parsed.arguments == arguments
