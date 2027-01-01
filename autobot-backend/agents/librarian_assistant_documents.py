# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pure builders for the knowledge-base document the librarian assistant stores."""

from datetime import datetime, timezone
from typing import Any, Dict


def build_document_content(content_data: Dict[str, Any]) -> str:
    """The text stored for one researched page: a header block, then the page content."""
    return (
        f"Title: {content_data.get('title', 'Untitled')}\n"
        f"Source: {content_data.get('url', 'Unknown')}\n"
        f"Domain: {content_data.get('domain', 'Unknown')}\n"
        f"Retrieved: {content_data.get('timestamp', 'Unknown')}\n\n"
        f"{content_data.get('content', '')}"
    )


def build_document_metadata(content_data: Dict[str, Any], assessment: Dict[str, Any]) -> Dict[str, Any]:
    """The metadata stored with one researched page."""
    return {
        "source": content_data.get("url", "web_research"),
        "domain": content_data.get("domain", "unknown"),
        "title": content_data.get("title", "Untitled"),
        "quality_score": assessment.get("score", 0.0),
        "recommendation": assessment.get("recommendation", "review"),
        "key_topics": assessment.get("key_topics", []),
        "is_trusted": content_data.get("is_trusted", False),
        "stored_by": "librarian_assistant",
        "timestamp": content_data.get("timestamp", datetime.now(tz=timezone.utc).isoformat()),
    }


async def storable_document(content_data: Dict[str, Any]) -> str | None:
    """:func:`build_document_content` as it may be stored, or None when the content check refuses it (#23753)."""
    from web_fetch.ingest import storable_page_text  # lazy: loads the content firewall

    return await storable_page_text(build_document_content(content_data), content_data.get("url", ""))
