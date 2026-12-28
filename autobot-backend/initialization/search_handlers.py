# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Answer a failed knowledge search with 503 on every route, not with a 500 or an empty result (#22373).

``SearchFailedError`` is a ``PassThroughError``, so ``with_error_handling`` and ``error_boundary``
re-raise it unchanged and this is the one place it becomes a response.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def register_search_handlers(app: FastAPI) -> None:
    """Map ``SearchFailedError`` and its subclasses onto a 503 for every router."""

    @app.exception_handler(SearchFailedError)
    async def _search_failed(request: Request, exc: SearchFailedError) -> JSONResponse:
        logger.error("knowledge search failed on %s %s: %s", request.method, request.url.path, type(exc).__name__)
        return JSONResponse(status_code=503, content={"detail": "Knowledge search failed"})
