# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One HTTP mapping of knowledge-base result messages to errors (#624, #1088, #22577).

``api/knowledge_tags.py`` and ``api/knowledge_collections.py`` each carried the same ``_raise_kb_error``;
``api/knowledge_categories.py`` carried its own pair. A missing fact is compared by equality to ``FACT_NOT_FOUND``;
the remaining not-found messages here are category, tag or collection results, whose text is not a shared constant,
so they still match by substring.
"""

from fastapi import HTTPException

from knowledge.fact_delete import FACT_NOT_FOUND
from utils.catalog_http_exceptions import raise_internal_error, raise_not_found


def raise_kb_error(error_message: str, default_code: int = 500) -> None:
    """Tag and collection endpoints: a missing fact or any not-found message is a 404, else ``default_code``."""
    if error_message == FACT_NOT_FOUND or "not found" in error_message.lower():
        raise HTTPException(status_code=404, detail=error_message)
    raise HTTPException(status_code=default_code, detail=error_message)


def raise_category_kb_error(error_message: str) -> None:
    """Category endpoints: 404 for a missing fact, category or resource, 409 for a conflict, else a 500."""
    if error_message == FACT_NOT_FOUND:
        raise HTTPException(status_code=404, detail=FACT_NOT_FOUND)
    error_lower = error_message.lower()
    if "not found" in error_lower:
        raise_not_found("Knowledge base resource")
    if "already exists" in error_lower or "has children" in error_lower:
        raise HTTPException(status_code=409, detail=error_message)
    raise_internal_error(error_message)


def raise_delete_category_error(result: dict) -> None:
    """Helper for delete_category. Ref: #1088."""
    error_message = result.get("message", "Unknown error")
    if "not found" in error_message.lower():
        raise HTTPException(status_code=404, detail=error_message)
    elif "has children" in error_message.lower():
        raise HTTPException(status_code=409, detail=error_message)
    else:
        raise HTTPException(status_code=400, detail=error_message)
