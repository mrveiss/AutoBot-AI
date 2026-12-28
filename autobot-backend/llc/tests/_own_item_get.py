# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stand-in for ``WorkItemService.get`` that keeps its company scope (#15989).

A mock that returns the item for any company makes a route look unscoped, or hides that it is.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock


def own_item_get(item: Any) -> AsyncMock:
    """Answers *item* to its own company only; ``None`` to any other, as the query does."""

    async def _get(_session: Any, _work_item_id: Any, *, company_id: str) -> Any:
        return item if item is not None and str(item.company_id) == str(company_id) else None

    return AsyncMock(side_effect=_get)
