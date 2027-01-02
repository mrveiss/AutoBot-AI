# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may submit a goal, asked the same way by every route that takes one (#620, #24482)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from autobot_shared.auth.permissions import role_value
from chat_command_gate import masked_model_input, refuse_command


def check_goal_permission(security_layer, user_role: str, goal: str) -> JSONResponse | None:
    """A 403 response when *user_role* may not submit a goal, audit-logged with *goal*; else None."""
    if not security_layer.check_permission(user_role, "allow_goal_submission"):
        security_layer.audit_log(
            "submit_goal",
            user_role,
            "denied",
            {"goal": goal, "reason": "permission_denied"},
        )
        return JSONResponse(status_code=403, content={"message": "Permission denied to submit goal"})
    return None


def goal_denied(app: Any, user: dict, goal: str) -> JSONResponse | None:
    """:func:`check_goal_permission` for the signed-in *user* of a request to *app*."""
    return check_goal_permission(app.state.security_layer, role_value(user.get("role")), goal)


def admit_goal(app: Any, user: dict, request: Any) -> JSONResponse | None:
    """A goal request as it may go on: 400 for a command, context masked, and the goal permission."""
    refuse_command(request.goal)
    request.context = masked_model_input(request.context)
    return goal_denied(app, user, request.goal)
