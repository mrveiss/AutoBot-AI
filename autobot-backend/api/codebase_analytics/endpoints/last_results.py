# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The read route for the last finished result of each analysis (#20491).

Access is checked by the codebase analytics router before the handler runs: administrator,
and access to the source named by ``source_id``.
"""

from fastapi import APIRouter

from api.schemas_last_results import LastResultResponse
from api.source_scope import SourceIdQuery, predates_last_sync
from autobot_shared.error_boundaries import ErrorCategory, bounded, with_error_handling
from utils.catalog_http_exceptions import get_catalog_http_exception
from utils.last_analysis_results import AnalysisSection, LastResultUnreadable, last_analysis_result

router = APIRouter()


@router.get("/last-results/{section}", response_model=LastResultResponse)
@bounded(60.0)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_last_analysis_result",
    error_code_prefix="CODEBASE",
)
async def get_last_analysis_result(section: AnalysisSection, source_id: SourceIdQuery) -> LastResultResponse:
    """The last finished result of *section* for one source; nothing is scanned."""
    try:
        stored = await last_analysis_result(section, source_id)
    except LastResultUnreadable:
        raise get_catalog_http_exception("API_0005", "The stored result cannot be read at the moment") from None
    if stored is None:
        return LastResultResponse(status="no_data", section=section.value)
    return LastResultResponse(
        status="success" if stored.result is not None else "too_large",
        section=section.value,
        completed_at=stored.completed_at,
        commit=stored.commit,
        stale=await predates_last_sync(source_id, stored.completed_at),
        result=stored.result,
    )
