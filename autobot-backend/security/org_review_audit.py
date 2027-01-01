# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A session opened with ownership enforcement off is still audit-logged (#17832).

The other modes log every open on their way to a decision. ``disabled`` decides nothing,
so this writes the same record alone; who gets access does not change. It records every
open, the caller's own included, as the other modes do, and it looks nothing up: the
organisation context of a session expires after a day while the organisation's list holds
it far longer, so a check on that context would leave a listed session unrecorded.
"""

from fastapi import Request

from services.feature_flags import EnforcementMode


async def audit_unenforced_review(validator, session_id: str, user_data: dict, request: Request) -> None:
    """Record the open. The record names the caller and the session, and claims no relation between them."""
    validator._audit_log_success(user_data["username"], session_id, request, EnforcementMode.DISABLED)
