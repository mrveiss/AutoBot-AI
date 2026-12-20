# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Slack Notification Hook for AgentLoop (Issue #4308)

Thin wrapper around SlackNotificationIntegration that:
- Loads configuration from environment variables at first use (lazy)
- Provides a no-op singleton when SLACK_BOT_TOKEN is absent
- Exposes fire-and-forget helpers used by AgentLoop

Environment variables:
    SLACK_BOT_TOKEN           — Slack bot token (xoxb-…); required to enable
    SLACK_NOTIFICATIONS_CHANNEL — Channel for task completion & status updates
                                  (default: #agent-notifications)
    SLACK_APPROVALS_CHANNEL   — Channel for approval request messages
                                  (default: same as SLACK_NOTIFICATIONS_CHANNEL)
    SLACK_APPROVER_IDS        — Comma-separated Slack user ids who may decide an approval
                                  when the session has no Slack remote target (#23292)
"""

from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key
from services.remote_approval_routing import RemoteApprovalRouting
from services.remote_target_verification import TargetVerdict

logger = get_logger(__name__)

_SLACK_NOTIFICATIONS_CHANNEL_DEFAULT = "#agent-notifications"


def context_session_id(context: Any) -> str | None:
    """The chat ``session_id`` a task was started with (``initial_context["session_id"]``), else None.

    Remote targets are keyed by chat session id, never by ``task_id`` (#14068, #23292).
    """
    metadata = getattr(context, "metadata", None)
    value = metadata.get("session_id") if isinstance(metadata, dict) else None
    return value if isinstance(value, str) and value else None


async def resolve_slack_approvers(session_id: str | None) -> tuple[str, ...]:
    """Slack user ids allowed to decide an approval for chat session *session_id* (#23292, #23307).

    A session whose Slack remote target holds: that target's senders win. No session id, no registered target or a
    non-Slack target: only the configured ``SLACK_APPROVER_IDS`` apply. A target that is registered but cannot be
    confirmed right now (an outage, a revoked token) admits nobody from Slack, not the configured list: an outage
    must never widen who may answer. Empty means nobody, so the approval can only be answered in the web UI.
    """
    state = await RemoteApprovalRouting().target_state(session_id) if session_id else None
    if state is not None and state.verdict in (TargetVerdict.UNKNOWN, TargetVerdict.DROP):
        return ()
    if state is not None and state.target is not None and state.target.platform == "slack":
        return state.target.allowed_senders
    return tuple(part.strip() for part in config.slack_approver_ids.split(",") if part.strip())


def _warn_if_web_only(approval_id: str, allowed_senders: tuple[str, ...]) -> None:
    """An approval nobody on Slack may answer must not look like a hang."""
    if not allowed_senders:
        logger.warning(
            "Slack approval %s has no allowed approvers; it can only be answered in the web UI "
            "(set SLACK_APPROVER_IDS or a Slack remote target)",
            approval_id,
        )


class _NullSlackHook:
    """No-op hook returned when Slack is not configured."""

    async def post_agent_status(self, agent_name: str, status: str, message: str, thread_ts: str | None = None) -> None:
        pass

    async def post_task_completion(
        self,
        task_id: str,
        task_title: str,
        agent_name: str,
        summary: str,
        status: str,
        duration_seconds: float,
    ) -> None:
        pass

    async def request_approval(
        self,
        approval_id: str,
        title: str,
        description: str,
        approval_type: str = "tool",
        requested_by: str = "AutoBot",
        allowed_senders: tuple[str, ...] = (),
    ) -> None:
        pass

    async def ask_human(
        self,
        question_id: str,
        question: str,
        choices: list[str] | None = None,
        task_id: str | None = None,
        allowed_senders: tuple[str, ...] = (),
    ) -> None:
        pass


class _SlackHook:
    """Active hook backed by SlackNotificationIntegration."""

    def __init__(self, token: str, notifications_channel: str, approvals_channel: str) -> None:
        from integrations.slack_integration import SlackNotificationIntegration
        from integrations.vault_bound_config import VaultBoundIntegrationConfig

        # The token is re-resolved from the vault on every call, so a rotation applies at once (#22628).
        config = VaultBoundIntegrationConfig.for_token(
            "SLACK_BOT_TOKEN", token, name="agent-loop-slack", provider="slack"
        )
        self._integration = SlackNotificationIntegration(config)
        self._notifications_channel = notifications_channel
        self._approvals_channel = approvals_channel

    async def post_agent_status(self, agent_name: str, status: str, message: str, thread_ts: str | None = None) -> None:
        params: Dict[str, Any] = {
            "channel": self._notifications_channel,
            "agent_name": agent_name,
            "status": status,
            "message": message,
        }
        if thread_ts:
            params["thread_ts"] = thread_ts
        try:
            await self._integration.post_agent_status(params)
        except Exception as exc:
            logger.debug("SlackHook.post_agent_status failed (non-critical): %s", exc)

    async def post_task_completion(
        self,
        task_id: str,
        task_title: str,
        agent_name: str,
        summary: str,
        status: str,
        duration_seconds: float,
    ) -> None:
        params: Dict[str, Any] = {
            "channel": self._notifications_channel,
            "task_id": task_id,
            "task_title": task_title,
            "agent_name": agent_name,
            "summary": summary,
            "status": status,
            "duration_seconds": duration_seconds,
        }
        try:
            await self._integration.post_task_completion(params)
        except Exception as exc:
            logger.debug("SlackHook.post_task_completion failed (non-critical): %s", exc)

    async def request_approval(
        self,
        approval_id: str,
        title: str,
        description: str,
        approval_type: str = "tool",
        requested_by: str = "AutoBot",
        allowed_senders: tuple[str, ...] = (),
    ) -> None:
        params: Dict[str, Any] = {
            "channel": self._approvals_channel,
            "approval_id": approval_id,
            "title": title,
            "description": description,
            "approval_type": approval_type,
            "requested_by": requested_by,
            "allowed_senders": list(allowed_senders),
        }
        _warn_if_web_only(approval_id, allowed_senders)
        try:
            await self._integration.request_approval(params)
        except Exception as exc:
            logger.debug("SlackHook.request_approval failed (non-critical): %s", exc)

    async def ask_human(
        self,
        question_id: str,
        question: str,
        choices: list[str] | None = None,
        task_id: str | None = None,
        allowed_senders: tuple[str, ...] = (),
    ) -> None:
        """Notify the Slack approvals channel that the agent needs a human answer (#10553).

        Human can reply via the /tasks/{task_id}/answer endpoint; the reply
        body must include the question_id to be routed correctly.
        """
        choices_text = " | ".join(choices) if choices else "free-form text"
        description = (
            f"Agent is waiting for your answer (question_id={question_id}).\n"
            f"Choices: {choices_text}\n"
            f"Reply via POST /api/agent-terminal/tasks/{task_id}/answer"
        )
        params: Dict[str, Any] = {
            "channel": self._approvals_channel,
            "approval_id": question_id,
            "title": f"Agent question: {question[:80]}",
            "description": description,
            "approval_type": "human_question",
            "requested_by": "AgentLoop",
            "allowed_senders": list(allowed_senders),
        }
        _warn_if_web_only(question_id, allowed_senders)
        try:
            await self._integration.request_approval(params)
        except Exception as exc:
            logger.debug("SlackHook.ask_human failed (non-critical): %s", exc)


# Module-level singleton; resolved lazily on first call to get_slack_hook().
_hook: Any | None = None


def get_slack_hook() -> Any:
    """Return the module-level Slack hook singleton.

    Reads SLACK_BOT_TOKEN from the environment.  Returns a _NullSlackHook
    (all no-ops) when the token is absent so callers need no guard.
    """
    global _hook
    if _hook is not None:
        return _hook

    try:
        token = resolve_provider_key("SLACK_BOT_TOKEN", config.slack_bot_token).strip()
    except VaultKeyUnavailableError as exc:
        # #18094: refused, not absent -- notifications are off for this call, said at ERROR,
        # and nothing is cached so a later successful hydration turns them back on.
        logger.error("Slack notifications disabled: %s", exc)
        return _NullSlackHook()
    if not token:
        logger.debug("SLACK_BOT_TOKEN not set — Slack notifications disabled")
        _hook = _NullSlackHook()
        return _hook

    notifications_channel = config.slack_notifications_channel.strip() or _SLACK_NOTIFICATIONS_CHANNEL_DEFAULT
    approvals_channel = config.slack_approvals_channel.strip() or notifications_channel

    logger.info(
        "Slack notifications enabled (channel=%s, approvals=%s)",
        notifications_channel,
        approvals_channel,
    )
    _hook = _SlackHook(token, notifications_channel, approvals_channel)
    return _hook
