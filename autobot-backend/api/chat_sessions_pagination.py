# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Page bound and opt-in pagination for the chat session routes (#620, #21998, #22100)."""

import json

from fastapi.responses import JSONResponse

from autobot_shared.env_utils import env_int
from exceptions import get_exceptions_lazy

CHAT_MAX_PER_PAGE = env_int("AUTOBOT_CHAT_MAX_PER_PAGE", default=100)  # one bound, every chat route (#22100)
DEFAULT_PER_PAGE = 50  # the messages route default; fills a missing partner on the list route


def _validate_pagination_params(page: int, per_page: int) -> None:
    """
    Validate pagination parameters and raise ValidationError if invalid.

    Issue #620. The boundary answers the error with a 4xx naming the range (#21998).

    Raises:
        ValidationError: page must be >= 1 and per_page within CHAT_MAX_PER_PAGE
    """
    if page < 1 or not 1 <= per_page <= CHAT_MAX_PER_PAGE:
        _, _, _, ValidationError, _ = get_exceptions_lazy()
        raise ValidationError(
            "Invalid pagination parameters",
            client_message=f"page must be >= 1 and per_page 1-{CHAT_MAX_PER_PAGE}",
        )


def resolve_list_page(page: int | None, per_page: int | None) -> tuple[int, int] | None:
    """Validated (page, per_page) when the caller asked for a page, else None (the full list, unchanged)."""
    if page is None and per_page is None:
        return None
    page = 1 if page is None else page
    per_page = DEFAULT_PER_PAGE if per_page is None else per_page
    _validate_pagination_params(page, per_page)
    return page, per_page


def paginate_listing(response: JSONResponse, page: int, per_page: int) -> JSONResponse:
    """Slice ``data.sessions`` to the requested page; ``count`` stays the total, as on the messages route."""
    body = json.loads(response.body)
    data = body.get("data")
    if isinstance(data, dict) and isinstance(data.get("sessions"), list):
        start = (page - 1) * per_page
        data["sessions"] = data["sessions"][start : start + per_page]
        data["page"], data["per_page"] = page, per_page
    return JSONResponse(content=body, status_code=response.status_code)
