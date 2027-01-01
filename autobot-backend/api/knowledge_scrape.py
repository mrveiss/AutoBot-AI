# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
POST /knowledge/scrape — Unified web scrape endpoint.

Issue #7401: Scrape-consolidation layer.

Exposes a single endpoint that:
1. Fetches the URL through :class:`web_fetch.WebFetcher` (supporting
   Jina/BS4/Playwright render modes).
2. Returns the markdown, raw HTML, and metadata to the caller.
3. Optionally ingests the result into ChromaDB when ``ingest=True``.

API contract::

    POST /knowledge/scrape
    {
      "url":    "https://...",
      "render": "auto" | "fast" | "playwright",   # default: "auto"
      "ingest": true | false,                       # default: false
      "format": "markdown" | "html" | "json",       # default: "markdown"
      "profile": "document"                         # default: "document" (#18826)
    }

    200 OK::
    {
      "url": "https://...",
      "markdown": "...",          # omitted when format != "markdown"
      "html": "...",              # omitted when format != "html"
      "metadata": {
        "title": "...",
        "fetched_at": "2026-05-10T..."
      },
      "indexed": true | false
    }

    When the content firewall refuses to store the page, ``indexed`` is false
    and the ``X-Not-Indexed-Reason`` header says why in general words (#23753).

    4xx / 5xx::
    {
      "success": false,
      "error_code": "...",
      "retryable": true | false
    }
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from api.knowledge_web_profile import require_profile_or_501
from api.schemas_knowledge_web import ScrapeMetadata, ScrapeRequest, ScrapeResponse
from auth_middleware import get_current_user
from auth_rbac import check_knowledge_write_permission
from autobot_shared.knowledge_headers import NOT_INDEXED_REASON_HEADER
from autobot_shared.logging_manager import get_logger
from security.withheld_notices import withheld_listener, withheld_sentence
from web_fetch import FetchResult, RenderMode, WebFetcher

logger = get_logger(__name__)

# #16375: mounted with no auth dependency. Owner decision: any signed-in user
# may scrape — only the web-research settings mutations stay admin-only.
router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("/scrape", response_model=ScrapeResponse, summary="Scrape and optionally ingest a URL")
async def scrape_url(
    request: ScrapeRequest,
    http_request: Request = None,  # injected by FastAPI
    current_user: dict = Depends(get_current_user),
    http_response: Response = None,  # type: ignore[assignment]  # injected by FastAPI
) -> ScrapeResponse:
    """Fetch *request.url* and return markdown content.

    The render mode controls which backend is tried:
    - ``auto``: Jina → BS4 → Playwright (default).
    - ``fast``: Jina → BS4 only (no Playwright).
    - ``playwright``: Skip Jina/BS4, go straight to Playwright JS render.

    When ``ingest=True``, the fetched content is chunked and embedded into
    ChromaDB via :mod:`web_fetch.ingest`.
    """
    if request.ingest:  # #18122: storing needs knowledge.write; scraping alone stays open (#16375)
        await check_knowledge_write_permission(http_request, current_user)
    render_mode = RenderMode(request.render)
    profile = require_profile_or_501(request.profile)
    result: FetchResult = await WebFetcher.fetch(request.url, render=render_mode, profile=profile)

    if not result.success:
        raise HTTPException(
            status_code=502,
            detail={
                "success": False,
                "error_code": result.error_code or "unknown",
                "retryable": result.retryable,
            },
        )

    fetched_at = datetime.now(tz=timezone.utc).isoformat()
    indexed = await _maybe_ingest(result, request.ingest, http_response)

    return ScrapeResponse(
        url=result.url,
        markdown=result.markdown if request.format in ("markdown", "json") else None,
        html=None,  # HTML not preserved by WebFetcher — markdown only
        metadata=ScrapeMetadata(title=result.title, fetched_at=fetched_at),
        indexed=indexed,
    )


async def _maybe_ingest(result: FetchResult, ingest: bool, http_response: Response | None) -> bool:
    """Ingest markdown into ChromaDB when *ingest* is True.

    Returns True when ingest was requested and at least one chunk was stored.
    Returns False when ingest is disabled, refused or fails (non-fatal).
    A firewall refusal is named in the response header.
    """
    if not ingest:
        return False
    try:
        from web_fetch.ingest import ingest_markdown

        held: list[str] = []
        with withheld_listener(lambda kind, reason: held.append(withheld_sentence(kind, reason))):
            indexed = await ingest_markdown(result.url, result.markdown, result.title)
        if held and http_response is not None:
            http_response.headers[NOT_INDEXED_REASON_HEADER] = held[0]
        return indexed
    except Exception as exc:
        logger.warning("scrape ingest failed for %s: %s", result.url, exc)
        return False
