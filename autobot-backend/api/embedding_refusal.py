# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Turn an embedding refusal into a visible HTTP failure (#18185)."""

from fastapi import HTTPException

from agents.npu_code_search_store import CodeIndexStale
from autobot_shared.embedding_model import EmbeddingUnavailableError, SearchFailedError


def reraise_http_or_refusal(exc: Exception) -> None:
    """First call in a route's broad ``except``: an HTTPException passes through, a refusal is a 503.

    A refused query space is a failed search with a reason, never "no results" and never a bare 500.
    Any other failed search is a 503 too (#22373). A code index that has to be built first is a 409 (#24409).
    """
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, CodeIndexStale):
        raise HTTPException(status_code=409, detail=str(exc)) from exc  # its text holds no path
    if isinstance(exc, EmbeddingUnavailableError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, SearchFailedError):
        raise HTTPException(status_code=503, detail="Knowledge search failed") from exc


def as_search_response(answer) -> dict:
    """A ``KB.search`` answer as ``{"results": [...]}``: basic mode returns the list itself (#22373)."""
    return answer if isinstance(answer, dict) else {"results": answer}
