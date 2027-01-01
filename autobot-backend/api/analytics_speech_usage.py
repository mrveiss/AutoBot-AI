# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What was sent to external speech providers, beside the language-model costs (#24516)."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from api.schemas_speech_usage import SpeechUsageResponse
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.time_utils import now_utc
from services.speech_usage import get_speech_usage

#: Mounted under ``/analytics/cost``.
router = APIRouter(tags=["analytics", "cost"])


@router.get("/speech", response_model=SpeechUsageResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_speech_usage",
    error_code_prefix="ANALYTICS_COST",
)
async def get_speech_usage_report(
    days: int = Query(default=30, ge=1, le=90, description="Number of days; the daily counters are kept for 90"),
    admin_check: bool = Depends(check_admin_permission),
):
    """Requests, amounts and costs per direction, provider and model; a cost nobody knows is counted, not priced."""
    end_date = now_utc()
    usage = await get_speech_usage(end_date - timedelta(days=days), end_date)
    if usage is None:
        raise HTTPException(status_code=503, detail="Speech usage cannot be read")
    return usage
