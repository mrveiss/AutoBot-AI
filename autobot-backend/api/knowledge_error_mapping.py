# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One HTTP mapping of knowledge-base result messages to errors (#624, #1088, #22577).

Split by what produced the message, never by OR-ing two forms:

* **Fact results** (``update_fact``, ``delete_fact``, the tag-on-a-fact and fact-collections calls) report a missing
  fact as exactly ``FACT_NOT_FOUND``. ``raise_fact_error`` compares by equality and has no substring rule.
* **Tag, collection and category results** carry text that is not a shared constant (``Tag 'x' not found``,
  ``Collection not found: id``, ``Category not found: id``), so ``raise_named_resource_error``,
  ``raise_category_kb_error`` and ``raise_delete_category_error`` still match by substring. The non-fact remainder:
  tag endpoints rename, delete, tag info and style update; collection endpoints get, update, add and remove facts,
  list facts and export; category endpoints create (``api/knowledge_categories.py``), update, delete, tree, children,
  ancestors, facts-in-category and path search.
* The assign-fact-to-category endpoint receives both kinds, told apart by equality first (``raise_assign_error``).
"""

from fastapi import HTTPException

from knowledge.fact_delete import FACT_NOT_FOUND
from utils.catalog_http_exceptions import raise_internal_error, raise_not_found


def raise_fact_error(error_message: str, default_code: int = 500) -> None:
    """A fact result: ``FACT_NOT_FOUND`` is a 404 carrying that exact detail, anything else ``default_code``."""
    if error_message == FACT_NOT_FOUND:
        raise HTTPException(status_code=404, detail=FACT_NOT_FOUND)
    raise HTTPException(status_code=default_code, detail=error_message)


def raise_if_fact_refused(result: dict) -> None:
    """A write refused for the entry's claim: 409 when busy, 503 when claims are down. Nothing was written."""
    for flag, status in (("busy", 409), ("unavailable", 503)):
        if result.get(flag):
            raise HTTPException(status_code=status, detail=result["message"])


def raise_named_resource_error(error_message: str, default_code: int = 500) -> None:
    """A tag or collection result: any not-found message is a 404, else ``default_code``."""
    if "not found" in error_message.lower():
        raise HTTPException(status_code=404, detail=error_message)
    raise HTTPException(status_code=default_code, detail=error_message)


def raise_category_kb_error(error_message: str) -> None:
    """A category result: 404 for a missing category or resource, 409 for a conflict, else a 500."""
    error_lower = error_message.lower()
    if "not found" in error_lower:
        raise_not_found("Knowledge base resource")
    if "already exists" in error_lower or "has children" in error_lower:
        raise HTTPException(status_code=409, detail=error_message)
    raise_internal_error(error_message)


def raise_assign_error(error_message: str) -> None:
    """Assign-fact-to-category: a missing fact by equality, else the message is a category result."""
    if error_message == FACT_NOT_FOUND:
        raise_fact_error(error_message)
    raise_category_kb_error(error_message)


def raise_delete_category_error(result: dict) -> None:
    """Helper for delete_category. Ref: #1088."""
    error_message = result.get("message", "Unknown error")
    if "not found" in error_message.lower():
        raise HTTPException(status_code=404, detail=error_message)
    elif "has children" in error_message.lower():
        raise HTTPException(status_code=409, detail=error_message)
    else:
        raise HTTPException(status_code=400, detail=error_message)
