# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A bridge call's result as the content firewall lets it travel on (#23752).

The check is the MCP client's (:func:`skills.sync.mcp_client.screened_value`); this only fits it to the
dispatcher's ``{"success", "result", "bridge"}`` outcome. An external server's result was checked by the client.
"""

from __future__ import annotations

from typing import Any

from security.content_firewall import ContentWithheld, TextMode


def text_mode(tool: dict | None, bridge: str) -> TextMode:
    """How the result of the registered *tool* is read: as SOURCE when its entry, of this *bridge*, declares it."""
    declared = tool is not None and tool.get("bridge") == bridge and tool.get("returns_file_text") is True
    return TextMode.SOURCE if declared else TextMode.READ


def _asks_for_approval(result: Any) -> bool:
    """Whether the bridge answered that a person has to approve the call first: nothing ran."""
    return isinstance(result, dict) and result.get("status") == "approval_required"


async def screened_outcome(outcome: dict, tool_name: str, tool: dict | None = None) -> dict:
    """*outcome* with its ``result`` checked, result and error text alike; a safe one comes back unchanged.

    *tool* is the tool's registry entry. A withheld result becomes the withheld notice on a failed outcome. A tool
    that ran stays marked as possibly run, so that it is not recorded as not having happened.
    """
    # lazy: the skills package is not loaded with the dispatcher
    from skills.sync.mcp_client import MAY_HAVE_RUN_NOTE, RAN_NOTE, screened_value

    result, bridge = outcome.get("result"), outcome.get("bridge") or ""
    if result is None:
        return outcome
    ran = bool(outcome.get("success") or outcome.get("may_have_run")) and not _asks_for_approval(result)
    note = "" if not ran else RAN_NOTE if outcome.get("success") else MAY_HAVE_RUN_NOTE
    mode = text_mode(tool, bridge)
    try:
        safe = await screened_value(result, label=tool_name, what="tool output", note=note, bridge=bridge, mode=mode)
    except ContentWithheld as exc:
        withheld = {**outcome, "success": False, "result": str(exc)}
        return {**withheld, "may_have_run": True} if ran else withheld
    return {**outcome, "result": safe}
