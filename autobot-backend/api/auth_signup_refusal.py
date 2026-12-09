# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The HTTP refusal for a signup the user service rejected (#22420).

Split out of ``api/auth.py``, which is frozen at its file-size ceiling (see ``auth_me.py``).
"""

from fastapi import HTTPException

from autobot_shared.user_management.user_service_errors import DuplicateUserError, ReservedUsernameError


def signup_refusal(exc: Exception) -> HTTPException | None:
    """Return the 400 for a reserved name or the 409 for a taken one; ``None`` for any other error."""
    if isinstance(exc, ReservedUsernameError):
        return HTTPException(status_code=400, detail="Username is reserved")
    if isinstance(exc, DuplicateUserError):
        return HTTPException(status_code=409, detail="Username already taken")
    return None
