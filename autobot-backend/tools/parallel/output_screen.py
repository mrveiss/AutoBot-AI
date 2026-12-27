# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The content firewall check on a parallel tool call's output (#10552, #23706)."""

from __future__ import annotations

from typing import Any, Optional, Tuple

from autobot_shared.logging_manager import get_logger
from security.content_firewall import ContentSource, apply_verdict, get_content_firewall, result_text
from security.detection_modes import TextMode
from security.withheld_notices import UNCHECKED, WITHHELD_STATUS, note_withheld
from tools.parallel.types import ParallelToolCall

logger = get_logger(__name__)


async def screen_output(call: ParallelToolCall, result: Any, task_id: Optional[str]) -> Tuple[Any, Optional[str]]:
    """``(what may travel on, None)``, or ``(None, why it was withheld)`` with ``call.output_withheld`` set.

    The tool has already run, so a failed inspection withholds too: a retry would repeat its side effects.
    """
    try:
        # READ: a tool's output goes back to the model and is never run as a command (#23751)
        verdict = await get_content_firewall().inspect(
            result_text(result),
            source=ContentSource.STDOUT,
            task_id=task_id,
            context_label=call.tool_name,
            mode=TextMode.READ,
            structured=not isinstance(result, str),
        )
        if not (verdict.blocked or verdict.escalated):
            safe = apply_verdict(verdict, result)  # for a structure this settles ``unclean``
            if not verdict.unclean:
                return safe, None
        reason = WITHHELD_STATUS
    except Exception as exc:  # noqa: BLE001 -- any failure must withhold, and its message may quote the output
        logger.warning("content firewall inspection of %s output failed: %s", call.tool_name, type(exc).__name__)
        note_withheld(ContentSource.STDOUT.value, UNCHECKED)
        reason = f"{WITHHELD_STATUS} (inspection failed)"
    call.output_withheld = True
    return None, reason
