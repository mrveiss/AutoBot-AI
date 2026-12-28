# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The element an index-addressed browser action is bound to (#23348).

``click_index`` / ``fill_index`` / ``select_index`` / ``hover_index`` name an element by its position in the
``browser_state`` menu. A position is not an identity: the same page re-rendered in another order sends an approved
"click 7" to a different element. So the call also carries what the approver is shown, and the approval fingerprint
(``shown_call_fingerprint``, which hashes every param) binds it:

- ``role`` and ``name`` of the element, copied from the menu line ``[N] role "name"``; both REQUIRED, non-empty.
- ``expected_element_count``: the menu's element count, REQUIRED.

The browser worker (``autobot-browser-worker/element-index.js``) refuses, without acting, unless the live element at
the index has that role and name. Names are compared after whitespace runs are collapsed to one space and the ends
trimmed; the comparison is otherwise exact and case-sensitive. This module is the one declaration of those params for
the chat-tool schemas, the MCP tool list and the request models.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

INDEX_BINDING_REQUIRED: list[str] = ["index", "role", "name", "expected_element_count"]

INDEX_FIELD: dict[str, Any] = {"type": "integer", "description": "Element index from the numbered element menu."}

INDEX_BINDING_PROPERTIES: dict[str, dict[str, Any]] = {
    "index": INDEX_FIELD,
    "role": {
        "type": "string",
        "minLength": 1,
        "description": 'Role of the element, copied from its menu line [N] role "name". Shown to the approver.',
    },
    "name": {
        "type": "string",
        "minLength": 1,
        "description": (
            'Name of the element, copied from its menu line [N] role "name". Shown to the approver. '
            "Compared with whitespace collapsed; otherwise exact and case-sensitive. "
            "An element with no name cannot be addressed by index."
        ),
    },
    "expected_element_count": {
        "type": "integer",
        "description": (
            "element_count of the browser_state call this index was chosen against. If the page changed, the "
            "action is refused without acting: call browser_state again."
        ),
    },
}


def index_tool_schema(
    description: str = "", extra_properties: dict[str, Any] | None = None, extra_required: list[str] | None = None
) -> dict[str, Any]:
    """JSON Schema of an index-addressed tool: the binding params plus the tool's own."""
    described = {"description": description} if description else {}
    return {
        "type": "object",
        **described,
        "properties": {**INDEX_BINDING_PROPERTIES, **(extra_properties or {})},
        "required": [*INDEX_BINDING_REQUIRED, *(extra_required or [])],
    }


class BrowserIndexBinding(BaseModel):
    """Request fields shared by every index-addressed browser endpoint; the three binding params are required."""

    index: int = Field(..., description="Element index from the numbered element menu")
    role: str = Field(..., min_length=1, description="Role of the element, from its browser_state menu line")
    name: str = Field(..., min_length=1, description="Name of the element, from its browser_state menu line")
    expected_element_count: int = Field(..., description="element_count of the browser_state the index came from")
    session_id: str | None = Field(
        None, description="Conversation/session id for isolated browser-context routing (#11539)"
    )
