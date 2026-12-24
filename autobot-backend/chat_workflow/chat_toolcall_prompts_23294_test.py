# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every TOOL_CALL example the prompts teach is strict JSON with no nested single quotes (#23294)."""

from __future__ import annotations

import json
from pathlib import Path

from chat_workflow.tool_call_args import parse_tool_args, tool_call_parse_report
from chat_workflow.tool_call_grammar import TOOL_CALL_PATTERN

PROMPTS = Path(__file__).parents[1] / "resources" / "prompts"
# The chat path loads system_prompt_simple (llm_handler._get_system_prompt).
CHAT_PROMPTS = ("chat/system_prompt.md", "chat/system_prompt_simple.md")
CALL_OPENING = "<TOOL_CALL name="


def _taught_prompts() -> dict[str, str]:
    """Relative name -> text of every .md prompt that holds a TOOL_CALL example."""
    texts = {p.relative_to(PROMPTS).as_posix(): p.read_text(encoding="utf-8") for p in sorted(PROMPTS.rglob("*.md"))}
    return {name: text for name, text in texts.items() if CALL_OPENING in text}


def _is_json_object(raw: str) -> bool:
    try:
        return isinstance(json.loads(raw), dict)
    except json.JSONDecodeError:
        return False


def test_every_taught_call_is_strict_json_with_no_single_quote():
    prompts = _taught_prompts()
    covered = f"covered prompt files: {', '.join(prompts)}"
    assert set(CHAT_PROMPTS) <= set(prompts), covered
    for name, text in prompts.items():
        params = [call[2] for call in TOOL_CALL_PATTERN.findall(text)]
        assert len(params) == text.count(CALL_OPENING), f"{name}: an example does not match the grammar; {covered}"
        bad = [raw for raw in params if "'" in raw or not _is_json_object(raw)]
        assert not bad, f"{name}: {bad}; {covered}"


def test_both_chat_prompts_state_the_quoting_rule():
    prompts = _taught_prompts()
    for name in CHAT_PROMPTS:
        rules = [line for line in prompts[name].splitlines() if "escape every double quote" in line]
        assert len(rules) == 1, f"{name}: expected one quoting rule line among {', '.join(CHAT_PROMPTS)}"


def test_the_find_example_keeps_its_inner_double_quotes():
    prompts = _taught_prompts()
    for name in CHAT_PROMPTS:
        commands = [parse_tool_args(c[2]).get("command") for c in TOOL_CALL_PATTERN.findall(prompts[name])]
        assert 'find backend -name "*.py" -type f' in commands, f"{name} (covered: {', '.join(CHAT_PROMPTS)})"


def test_a_call_holding_both_quote_kinds_parses():
    call = """<TOOL_CALL name="execute_command" params='{"command":"echo \\"it's\\""}'>say it</TOOL_CALL>"""
    report = tool_call_parse_report(call)
    assert report.parsed == 1 and report.failed == 0
