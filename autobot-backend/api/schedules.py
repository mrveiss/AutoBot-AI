# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /api/schedules/preview``: the next runs of a schedule, computed as the scheduler does (#18432).

It reads and stores nothing, so it needs a signed-in user and no company check.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

from api.schemas_schedule import SchedulePreviewRequest, SchedulePreviewResponse
from api.user_management.dependencies import get_current_user
from autobot_shared.schedule_spec import ScheduleError, check_schedule_spec, next_runs

router = APIRouter()


@router.post("/preview", response_model=SchedulePreviewResponse)
async def preview_schedule(
    body: SchedulePreviewRequest, _current_user: dict = Depends(get_current_user)
) -> SchedulePreviewResponse:
    spec = body.spec.model_dump()
    now = datetime.now(tz=timezone.utc)
    try:
        check_schedule_spec(spec, now)
    except ScheduleError as refused:
        detail = {"error_code": refused.code, "error_params": refused.params}
        raise HTTPException(status_code=422, detail=detail) from None
    return SchedulePreviewResponse(
        kind=spec["kind"], next_runs=[run.isoformat() for run in next_runs(spec, now, body.count)]
    )
