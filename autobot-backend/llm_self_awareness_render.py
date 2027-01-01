# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Self-awareness block renderers, split out of ``llm_self_awareness.py`` (#22268).

The owner decision on #12542: a chat turn gets a pointer to the self-model query tool (#22278),
not the data, and only when the turn asks about AutoBot itself. The full block is for a caller that
asks for detailed context.
"""

from typing import Any, Dict, List

from tools.tool_records import SELF_MODEL_QUERY_TOOL_NAME

_BEGIN = "[SYSTEM CONTEXT - AutoBot Self-Awareness]\n"
_END = "[END SYSTEM CONTEXT]\n\n"
#: Wording of a turn that asks about AutoBot itself; only such a turn gets the pointer.
SELF_QUESTIONS = (
    "your capabilit",
    "your feature",
    "your status",
    "your phase",
    "what can you do",
    "what are you running",
)


def render_capability_lines(categories: Dict[str, List[str]]) -> str:
    """One line per non-empty category, at most 5 names each."""
    lines = []
    for category, caps in categories.items():
        if caps:
            more = f" (and {len(caps) - 5} more)" if len(caps) > 5 else ""
            lines.append(f"- {category.title()}: {', '.join(caps[:5])}{more}")
    return "\n".join(lines) + "\n" if lines else ""


def with_awareness_pointer(prompt: str) -> str:
    """*prompt*, prefixed with where to look when it asks about AutoBot itself; it carries no state."""
    if not any(phrase in prompt.lower() for phrase in SELF_QUESTIONS):
        return prompt
    return (
        f"{_BEGIN}You are AutoBot. For what you run and whether it works, "
        f"call the {SELF_MODEL_QUERY_TOOL_NAME} tool.\n{_END}{prompt}"
    )


def render_awareness_block(context: Dict[str, Any]) -> str:
    """Render the detailed block from a ``get_system_context`` result."""
    identity, caps = context["system_identity"], context["current_capabilities"]
    phases, ops, metrics = context["phase_information"], context["operational_status"], context["system_metrics"]
    auto = "Enabled" if ops["auto_progression_enabled"] else "Disabled"
    return (
        f"{_BEGIN}"
        "You are AutoBot, an advanced AI-powered automation and development assistant.\n\n"
        "Current System State:\n"
        f"- Phase: {identity['current_phase']}\n"
        f"- System Maturity: {identity['system_maturity']}%\n"
        f"- Active Capabilities: {caps['count']} capabilities across {len(caps['categories'])} categories\n\n"
        "Your Current Capabilities by Category:\n"
        f"{render_capability_lines(caps['categories'])}\n"
        "System Metrics:\n"
        f"- Maturity Score: {metrics['maturity_score']}%\n"
        f"- Validation Score: {metrics['validation_score']}%\n"
        f"- Completed Phases: {phases['completed_phases']}/{phases['total_phases']}\n\n"
        "Operational Status:\n"
        f"- Auto-progression: {auto}\n"
        f"- Milestones Achieved: {ops['milestones_achieved']}\n\n"
        f"For endpoint and per-capability detail, call the {SELF_MODEL_QUERY_TOOL_NAME} tool.\n"
        f"{_END}"
    )
