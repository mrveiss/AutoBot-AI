# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A bridge call's result as the content firewall lets it travel on (#23752).

The check is the MCP client's (:func:`skills.sync.mcp_client.screened_value`); this only fits it to the
dispatcher's ``{"success", "result", "bridge"}`` outcome. An external server's result was checked by the client.

What the file and git tools read is checked as SOURCE only when it is the project's own text
(:func:`utils.project_tree.in_project_tree`); a file from anywhere else gets the full check. Each file of a batch is
checked on its own.
"""

from __future__ import annotations

import asyncio
from typing import Any

from autobot_shared.ssot_config import config
from security.content_firewall import ContentWithheld, TextMode
from security.mcp_binary_fields import SCREEN_MAX_CHARS
from security.structured_content import plain_text
from utils.project_tree import in_project_tree

#: What the answer of a file or git tool says when the check took characters out of its text.
_CLEANED_NOTES = {
    TextMode.SOURCE: "Invisible characters were taken out of this text. What is stored still holds them.",
    TextMode.READ: "The content check took characters out of this text. What is stored still holds them.",
}
_UNNAMED = "(a path that did not pass the content check)"


def declares_file_text(tool: dict | None, bridge: str) -> bool:
    """Whether the registered *tool* is one of this *bridge* whose entry declares text read from files or git."""
    return tool is not None and tool.get("bridge") == bridge and tool.get("returns_file_text") is True


def text_mode(tool: dict | None, bridge: str, place: object) -> TextMode:
    """How what *tool* read at *place*, a file or a repository, is checked: as SOURCE only in the project's own tree."""
    own = declares_file_text(tool, bridge) and in_project_tree(place, config.path)
    return TextMode.SOURCE if own else TextMode.READ


def _asks_for_approval(result: Any) -> bool:
    """Whether the bridge answered that a person has to approve the call first: nothing ran."""
    return isinstance(result, dict) and result.get("status") == "approval_required"


async def _screened(
    value: Any, tool_name: str, note: str = "", bridge: str = "", mode: TextMode = TextMode.READ
) -> Any:
    # lazy: the skills package is not loaded with the dispatcher
    from skills.sync.mcp_client import screened_value

    return await screened_value(value, label=tool_name, what="tool output", note=note, bridge=bridge, mode=mode)


async def _checked_text(answer: Any, tool: dict | None, tool_name: str, bridge: str, note: str = "") -> Any:
    """One *answer*, checked as the place it names asks for; a file's answer says when characters were taken out."""
    place = (answer.get("path") or answer.get("repository")) if isinstance(answer, dict) else None
    mode = await asyncio.to_thread(text_mode, tool, bridge, place)
    safe = await _screened(answer, tool_name, note, bridge, mode)
    if safe == answer or not isinstance(safe, dict) or not declares_file_text(tool, bridge):
        return safe
    return {**safe, "content_note": _CLEANED_NOTES[mode]}


async def _withheld_entry(answer: Any, tool_name: str, reason: str) -> dict:
    """What a batch says of a file it withholds: its path, when that may be shown, and why."""
    path = answer.get("path") if isinstance(answer, dict) else None
    try:
        shown = isinstance(path, str) and await _screened(path, tool_name) == path
    except ContentWithheld:
        shown = False
    return {"path": path if shown else _UNNAMED, "reason": reason}


async def _checked_batch(batch: dict, tool: dict | None, tool_name: str, bridge: str, note: str) -> dict:
    """A *batch* of files with each checked on its own: the others come back beside one that is withheld.

    All of them together stay within the limit of one answer, as the text of a single one does.
    """
    kept: list = []
    withheld: list = []
    left = SCREEN_MAX_CHARS
    for answer in batch["results"]:
        size = len(plain_text(answer))
        if size > left:
            reason = f"{size} characters; {left} are left of the {SCREEN_MAX_CHARS} one answer may hold."
            withheld.append(await _withheld_entry(answer, tool_name, reason))
            continue
        try:
            kept.append(await _checked_text(answer, tool, tool_name, bridge))
            left -= size
        except ContentWithheld as exc:
            withheld.append(await _withheld_entry(answer, tool_name, str(exc)))
    rest = await _screened({key: part for key, part in batch.items() if key != "results"}, tool_name, note)
    return {**rest, "files_read": len(kept), "results": kept, **({"withheld": withheld} if withheld else {})}


async def _checked_result(result: Any, tool: dict | None, tool_name: str, bridge: str, note: str) -> Any:
    """*result* as it may travel on. Raises :class:`ContentWithheld` when none of it may."""
    if declares_file_text(tool, bridge) and isinstance(result, dict) and isinstance(result.get("results"), list):
        return await _checked_batch(result, tool, tool_name, bridge, note)
    return await _checked_text(result, tool, tool_name, bridge, note)


async def screened_outcome(outcome: dict, tool_name: str, tool: dict | None = None) -> dict:
    """*outcome* with its ``result`` checked, result and error text alike; a safe one comes back unchanged.

    *tool* is the tool's registry entry. A withheld result becomes the withheld notice on a failed outcome. A tool
    that ran stays marked as possibly run, so that it is not recorded as not having happened.
    """
    from skills.sync.mcp_client import MAY_HAVE_RUN_NOTE, RAN_NOTE  # lazy, as in _screened

    result, bridge = outcome.get("result"), outcome.get("bridge") or ""
    if result is None:
        return outcome
    ran = bool(outcome.get("success") or outcome.get("may_have_run")) and not _asks_for_approval(result)
    note = "" if not ran else RAN_NOTE if outcome.get("success") else MAY_HAVE_RUN_NOTE
    try:
        safe = await _checked_result(result, tool, tool_name, bridge, note)
    except ContentWithheld as exc:
        withheld = {**outcome, "success": False, "result": str(exc)}
        return {**withheld, "may_have_run": True} if ran else withheld
    return {**outcome, "result": safe}
