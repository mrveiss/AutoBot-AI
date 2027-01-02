# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response model of the last-results read route (#20491)."""

from typing import Any, Dict, Literal

from pydantic import BaseModel


class LastResultResponse(BaseModel):
    """The kept result of one analysis; ``too_large`` means the run finished but its result was not kept."""

    status: Literal["success", "no_data", "too_large"]
    section: str
    completed_at: str | None = None
    commit: str | None = None
    stale: bool = False
    result: Dict[str, Any] | None = None
    latest_run: Literal["running", "failed"] | None = None  # pattern analysis only
    latest_task_id: str | None = None
