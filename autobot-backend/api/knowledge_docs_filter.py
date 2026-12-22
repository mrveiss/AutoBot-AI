# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Filter, sort and paginate the documentation-browser listing (Issue #165).

Split out of ``api/knowledge.py`` (#22577) so that module stays under its size ceiling. The route in
``api/knowledge.py`` imports these back.
"""

from api.schemas_knowledge import DocsBrowseRequest


def _filter_docs(docs: list, request: DocsBrowseRequest) -> list:
    """
    Apply filters to document list.

    Issue #165: Filters by category, doc_type, and file_path_pattern.
    """
    filtered = docs

    # Filter by category (from file path detection)
    if request.category:
        category_lower = request.category.lower()
        filtered = [
            d
            for d in filtered
            if category_lower in d.get("file_path", "").lower() or d.get("category", "").lower() == category_lower
        ]

    # Filter by doc_type
    if request.doc_type:
        doc_type_lower = request.doc_type.lower()
        filtered = [
            d
            for d in filtered
            if d.get("doc_type", "").lower() == doc_type_lower
            or d.get("file_path", "").lower().endswith(f".{doc_type_lower}")
        ]

    # Filter by file path pattern
    if request.file_path_pattern:
        pattern = request.file_path_pattern.lower()
        filtered = [d for d in filtered if pattern in d.get("file_path", "").lower()]

    # Filter by search query (title match)
    if request.search_query:
        query_lower = request.search_query.lower()
        filtered = [
            d
            for d in filtered
            if query_lower in d.get("title", "").lower() or query_lower in d.get("file_path", "").lower()
        ]

    return filtered


def _sort_docs(docs: list, sort_by: str, sort_order: str) -> list:
    """Sort documents by specified field and order."""
    reverse = sort_order == "desc"
    return sorted(docs, key=lambda d: d.get(sort_by, ""), reverse=reverse)


def _paginate_docs(docs: list, page: int, page_size: int) -> tuple:
    """Paginate document list. Returns (paginated_docs, total_count, total_pages)."""
    total = len(docs)
    total_pages = (total + page_size - 1) // page_size if total > 0 else 1
    start = (page - 1) * page_size
    end = start + page_size
    return docs[start:end], total, total_pages
