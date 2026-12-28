# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A bridge call's result as the content firewall lets it travel on (#23752).

The check is the MCP client's (:func:`skills.sync.mcp_client.screened_value`); this only fits it to the
dispatcher's ``{"success", "result", "bridge"}`` outcome. An external server's result was checked by the client.
"""

from __future__ import annotations

from security.content_firewall import ContentWithheld


async def screened_outcome(outcome: dict, tool_name: str) -> dict:
    """*outcome* with its ``result`` checked, result and error text alike; a safe one comes back unchanged.

    A withheld result becomes the withheld notice on a failed outcome. A tool that ran stays marked as possibly
    run, so that it is not recorded as not having happened.
    """
    # lazy: the skills package is not loaded with the dispatcher
    from skills.sync.mcp_client import MAY_HAVE_RUN_NOTE, RAN_NOTE, screened_value

    if outcome.get("result") is None:
        return outcome
    ran = outcome.get("success") or outcome.get("may_have_run")
    note = RAN_NOTE if outcome.get("success") else MAY_HAVE_RUN_NOTE if ran else ""
    try:
        result = await screened_value(
            outcome.get("result"), label=tool_name, what="tool output", note=note, bridge=outcome.get("bridge", "")
        )
    except ContentWithheld as exc:
        withheld = {**outcome, "success": False, "result": str(exc)}
        return {**withheld, "may_have_run": True} if ran else withheld
    return {**outcome, "result": result}
