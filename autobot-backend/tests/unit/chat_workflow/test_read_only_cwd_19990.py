# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19990: the line check judges a read against the shell's working directory, and holds one it cannot place."""

from unittest.mock import AsyncMock, patch

import pytest

from autobot_shared.ai_lines import AiLine
from services.ai_line_enforcement import resolve_action_line

_ENF = "services.ai_line_enforcement"
_USER = "11111111-1111-1111-1111-111111111111"


async def _line(command: str, cwd=None) -> AiLine:
    with (
        patch(f"{_ENF}._stored", AsyncMock(return_value=(None, False))),
        patch("chat_workflow.approval_baseline.baseline_approval_categories", AsyncMock(return_value=[])),
    ):
        resolution = await resolve_action_line("execute_command", {"command": command}, None, user_id=_USER, cwd=cwd)
    return resolution.line


@pytest.mark.asyncio
async def test_a_device_read_from_the_root_directory_is_not_line_1():
    assert await _line("cat dev/zero", "/") is not AiLine.AUTONOMOUS


@pytest.mark.asyncio
async def test_a_relative_read_with_no_directory_is_not_line_1():
    assert await _line("cat dev/zero") is not AiLine.AUTONOMOUS
    assert await _line("cat notes.txt") is not AiLine.AUTONOMOUS


@pytest.mark.asyncio
async def test_the_passed_directory_is_what_decides():
    assert await _line("cat notes.txt", "/home") is AiLine.AUTONOMOUS
    assert await _line("cat dev/zero", "/home") is AiLine.AUTONOMOUS  # /home/dev/zero is an ordinary path


@pytest.mark.asyncio
async def test_an_absolute_read_needs_no_directory():
    assert await _line("cat /etc/hostname") is AiLine.AUTONOMOUS
