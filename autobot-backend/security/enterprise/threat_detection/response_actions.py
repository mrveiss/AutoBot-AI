# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Automated responses of the threat-detection engine that live outside the engine module (#21853).

``pause_agent`` is the response the ``agent_action`` volume rule (#18844) asks for: a flooding agent is paused through
the company agent control, as a system actor. It is OFF unless ``response_actions.auto_pause_agent`` is true, so by
default the same threat only alerts. The agent is named by the audit event itself (``company_id`` and ``agent_id`` in
its details, only ever a platform-assigned company agent id -- see ``enforce_line``); a threat without both, or
whose agent is not in that company, is never paused on a guess.
"""

from __future__ import annotations

from typing import Any

from autobot_shared.logging_manager import get_logger
from module_connections import SECURITY_AGENT_CONTROLS, SECURITY_AGENT_NOT_FOUND, connections

logger = get_logger(__name__)

#: Response-action config keys that stay OFF when the config does not name them; every other key defaults to on.
DEFAULT_OFF_KEYS = frozenset({"auto_block_critical", "auto_pause_agent"})

#: Labels an analyzer emits that have no automated handler: recorded intent, no automated handler. Tracked in #22467;
#: this set may only shrink -- handle a label (add it to ``_get_response_action_handler``) and remove it here.
ADVISORY_ONLY = frozenset(
    {
        "block_command",
        "document_incident",
        "enhanced_monitoring",
        "lock_account",
        "monitor_api_usage",
        "monitor_user",
        "quarantine_session",
        "require_additional_auth",
        "require_manager_approval",
        "scan_with_antivirus",
    }
)

_PAUSE_REASON = (
    "Paused by service:threat-detection: agent_action volume {rate}/min over the limit of {limit} (threat {threat_id})"
)


def warn_unhandled(action: str) -> None:
    """An emitted label that is neither handled nor advisory is a wiring gap: say so instead of skipping silently."""
    if action not in ADVISORY_ONLY:
        logger.warning("Threat response action %r has no handler and is not listed as advisory", action)


async def run_action(action: str, handler: Any, args: Any) -> bool:
    """Run one response handler; ``True`` on success, ``False`` (logged) when it raised."""
    try:
        await (handler(*args) if isinstance(args, tuple) else handler(args))
    except Exception as exc:
        logger.error("Response action %s failed: %s", action, exc)
        return False
    return True


def _log_unattributed_pause(event_id: str, company_id: Any) -> None:
    """Say why a ``pause_agent`` threat was alert-only: the event names no company, or no agent."""
    logger.warning(
        "pause_agent not applied for threat %s: the event names no %s", event_id, "agent" if company_id else "company"
    )


async def pause_flooding_agent(threat: Any) -> None:
    """Pause the agent the threat's audit event names; with no company or agent on it, alert only (and say why)."""
    attribution = threat.raw_event.get("details") or {}
    company_id, agent_id = attribution.get("company_id"), attribution.get("agent_id")
    if not (company_id and agent_id):
        _log_unattributed_pause(threat.event_id, company_id)
        return
    # Imported here: the engine is built inside the audit write path; the company-controls graph is heavy.
    controls = connections.require(SECURITY_AGENT_CONTROLS)  # none: the action reports failed (#23842)
    agent_not_found = connections.require(SECURITY_AGENT_NOT_FOUND)
    from user_management.database import get_async_session_factory

    reason = _PAUSE_REASON.format(
        rate=threat.details.get("request_rate"), limit=threat.details.get("rate_limit"), threat_id=threat.event_id
    )
    async with get_async_session_factory()() as session:
        try:
            paused = await controls().auto_pause_agent(session, str(company_id), str(agent_id), reason)
        except agent_not_found:
            # The pause is company-scoped: no such agent in THIS company (a mismatched or unknown pairing).
            logger.warning(
                "pause_agent refused for threat %s: agent %s is not in company %s",
                threat.event_id,
                agent_id,
                company_id,
            )
            return
        await session.commit()
    logger.warning("SECURITY ACTION: agent %s %s", agent_id, "paused" if paused else "not pausable (terminated)")
