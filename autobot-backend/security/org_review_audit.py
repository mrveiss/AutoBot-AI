# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An organisation review is audit-logged with ownership enforcement off too (#17832).

The other modes log it on their way to a decision. ``disabled`` decides nothing, so
this writes the record alone; who gets access does not change.
"""

from fastapi import Request

from autobot_shared.logging_manager import get_logger
from services.feature_flags import EnforcementMode

logger = get_logger(__name__)


async def audit_unenforced_review(validator, session_id: str, user_data: dict, request: Request) -> None:
    """Log the open when the caller reviews a session of their own organisation. Never raises."""
    try:
        if await validator._is_org_admin_access(user_data, session_id):
            validator._audit_log_success(user_data["username"], session_id, request, EnforcementMode.DISABLED)
    except Exception as exc:
        logger.error("Failed to audit an organisation review: %s", exc)
