# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A tool added to the approval set is held on both paths (#13250).

The graph decides at plan time whether a call needs a card; the dispatch seam decides again right before the
call runs. Every case here asks both, so a policy change that reaches only one of them fails.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from autobot_shared.ai_lines import AiLine
from autobot_shared.tool_catalogue import APPROVAL_CATEGORY_TOOLS
from chat_workflow.graph import _tool_call_needs_approval
from tests.unit.chat_workflow.test_ai_line_support import VERIFIED_COMPANY, ai_line_world, arun_guard, hold_kind

TOOL = "crm"
CATEGORY = "browser actions"


def _ctx(declared=()) -> SimpleNamespace:
    return SimpleNamespace(
        requires_approval_before=list(declared),
        work_item_id=None,
        context={"verified_company_id": VERIFIED_COMPANY},
        session_id="s",
    )


async def _asked(name: str, declared=(), **world) -> tuple[bool, str | None]:
    """``(whether the graph plans a card, what the dispatch seam does)``; the second is None when the call runs."""
    with ai_line_world(**world):
        planned = await _tool_call_needs_approval({"name": name, "params": {}}, _ctx(declared))
    message, _ = await arun_guard({"name": name, "params": {}}, _ctx(declared), [], **world)
    return planned, hold_kind(message)


def _in_the_approval_set():
    return patch.dict(APPROVAL_CATEGORY_TOOLS, {CATEGORY: (*APPROVAL_CATEGORY_TOOLS[CATEGORY], TOOL)})


@pytest.mark.asyncio
async def test_a_tool_added_to_the_approval_set_is_held_on_both_paths():
    assert await _asked(TOOL, stored=AiLine.AUTONOMOUS) == (False, None)
    with _in_the_approval_set():
        assert await _asked(TOOL, stored=AiLine.AUTONOMOUS) == (True, "held")


@pytest.mark.asyncio
async def test_a_category_a_work_item_declares_holds_on_both_paths():
    world = {"stored": AiLine.AUTONOMOUS, "slm_relaxed": [CATEGORY]}
    with _in_the_approval_set():
        assert await _asked(TOOL, **world) == (False, None)
        assert await _asked(TOOL, declared=[CATEGORY], **world) == (True, "held")


@pytest.mark.asyncio
async def test_a_read_runs_without_a_card_on_both_paths():
    assert await _asked("web_search") == (False, None)
