# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Page bound and opt-in pagination for the chat session routes (#620, #21998, #22100)."""

from autobot_shared.env_utils import env_int_clamped
from exceptions import get_exceptions_lazy

CHAT_MAX_PER_PAGE = env_int_clamped("AUTOBOT_CHAT_MAX_PER_PAGE", 100, min_v=1)  # one bound, every chat route (#22100)
SessionListing = tuple[dict, str]  # the (data, message) one listing branch yields
#: The messages route default; fills a missing partner on the list route. Never above the bound, or a request
#: leaning on the default would fail the route's own range check under a small AUTOBOT_CHAT_MAX_PER_PAGE.
DEFAULT_PER_PAGE = min(50, CHAT_MAX_PER_PAGE)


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


def page_listing(data: dict, paging: tuple[int, int] | None) -> dict:
    """``data`` with ``sessions`` sliced to the page and the page fields echoed; unpaged when ``paging`` is None.

    ``count`` stays the scoped total; ``unassigned`` / ``unassigned_count`` are never paged.
    """
    if paging is None:
        return data
    page, per_page = paging
    start = (page - 1) * per_page
    return {**data, "sessions": data["sessions"][start : start + per_page], "page": page, "per_page": per_page}
