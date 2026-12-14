# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response model of the similar-documents route (#18751).

A companion to ``api.schemas_knowledge``, which is at its file-size ceiling and cannot take a new model.
"""

from typing import Any, List

from pydantic import BaseModel


class KnowledgeSimilarDocumentsResponse(BaseModel):
    """Response for GET /documents/{document_id}/similar: search-result shaped, like POST /search."""

    success: bool
    results: List[Any]
