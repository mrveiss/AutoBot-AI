# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Block Kit layout of a Slack approval request message (split from slack_integration, #23292)."""

from typing import Any, Dict, List

_BUTTON_ROW_HINT = "Reply *approve* or *reject* in this thread, or use the buttons below."


def _button(label: str, verb: str, style: str, approval_id: str) -> Dict[str, Any]:
    return {
        "type": "button",
        "text": {"type": "plain_text", "text": label, "emoji": True},
        "style": style,
        "value": f"{verb}:{approval_id}",
        "action_id": f"approval_{verb}_{approval_id}",
    }


def _approval_actions(approval_id: str) -> Dict[str, Any]:
    """The approve/reject button row of an approval message."""
    return {
        "type": "actions",
        "elements": [
            _button("Approve", "approve", "primary", approval_id),
            _button("Reject", "reject", "danger", approval_id),
        ],
    }


def _header_blocks(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Title plus the type / requester fields."""
    return [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f":rotating_light: Approval Required: {params['title']}",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Type:*\n{params.get('approval_type', 'action')}"},
                {"type": "mrkdwn", "text": f"*Requested by:*\n{params.get('requested_by', 'AutoBot')}"},
            ],
        },
    ]


def approval_blocks(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Block Kit layout for an approval request message."""
    return [
        *_header_blocks(params),
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Description:*\n{params['description']}"}},
        {"type": "divider"},
        {"type": "section", "text": {"type": "mrkdwn", "text": _BUTTON_ROW_HINT}},
        _approval_actions(params["approval_id"]),
    ]
