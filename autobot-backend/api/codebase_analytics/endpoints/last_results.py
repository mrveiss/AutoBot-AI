# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The read route for the last finished result of each analysis (#20491).

Access is checked by the codebase analytics router before the handler runs: administrator,
and access to the source named by ``source_id``.
"""

import asyncio

from fastapi import APIRouter, Response

from api.schemas_last_results import LastResultResponse
from api.source_scope import SourceIdQuery, latest_run_fields, predates_last_sync, source_scoped_prefix
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from utils.catalog_http_exceptions import get_catalog_http_exception
from utils.last_analysis_results import AnalysisSection, LastResultUnreadable, last_analysis_result

router = APIRouter()


def _response_bytes(fields: dict) -> bytes:
    return LastResultResponse(**fields).model_dump_json().encode("utf-8")


async def _json_answer(**fields) -> Response:
    """The reply, validated and encoded in a worker thread: a kept result can be tens of MiB."""
    return Response(await asyncio.to_thread(_response_bytes, fields), media_type="application/json")


async def _going_run(section: AnalysisSection, source_id: str) -> dict:
    """The run state of the pattern analysis, which has no cached route of its own to say it."""
    if section is not AnalysisSection.PATTERN_SUMMARY:
        return {}
    from api.codebase_analytics.endpoints.pattern_analysis import _REDIS_PREFIX  # lazy: a heavy module

    return await latest_run_fields(source_scoped_prefix(_REDIS_PREFIX, source_id))


@router.get("/last-results/{section}", response_model=LastResultResponse)
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_last_analysis_result",
    error_code_prefix="CODEBASE",
)
async def get_last_analysis_result(section: AnalysisSection, source_id: SourceIdQuery) -> Response:
    """The last finished result of *section* for one source; nothing is scanned."""
    try:
        stored = await last_analysis_result(section, source_id)
    except LastResultUnreadable:
        raise get_catalog_http_exception("API_0005", "The stored result cannot be read at the moment") from None
    run = await _going_run(section, source_id)
    if stored is None:
        return await _json_answer(status="no_data", section=section.value, **run)
    return await _json_answer(
        status="success" if stored.result is not None else "too_large",
        section=section.value,
        completed_at=stored.completed_at,
        commit=stored.commit,
        stale=await predates_last_sync(source_id, stored.completed_at),
        result=stored.result,
        **run,
    )
