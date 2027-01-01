# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Complete a playbook token's audit row with what the request answered (#20248).

The row is written when the token is presented, before the route's permission gate
(``services/playbook_access.py``). Only here is the result known.
"""

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response


class PlaybookAuditResultMiddleware(BaseHTTPMiddleware):
    """Record the response status for a request a playbook token was accepted on."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        answered = 500  # an exception that leaves the route is answered with this
        try:
            response = await call_next(request)
            answered = response.status_code
            return response
        finally:
            log_id = getattr(request.state, "playbook_audit_id", None)
            if log_id:
                from services.playbook_access import record_playbook_result  # noqa: PLC0415 -- rarely needed

                await record_playbook_result(log_id, answered)
