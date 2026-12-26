# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
POST /knowledge/crawl — BFS web crawl with optional KB ingest.

Issue #7508: Thin HTTP route wrapping WebCrawlerConnector.crawl().

API contract::

    POST /knowledge/crawl
    {
      "seeds":          ["https://..."],
      "max_depth":      1,           # default: 1
      "max_pages":      100,         # default: 100
      "respect_robots": true,        # default: true
      "ingest":         true,        # default: true
      "same_origin":    true,        # default: true
      "render":         "auto",      # default: "auto"
      "profile":        "document"   # default: "document" (#18826)
    }

    200 OK::
    {
      "pages":   [{"url": "...", "markdown": "...", "depth": 0, "success": true}, ...],
      "count":   N,
      "indexed": true | false
    }

    502::
    {
      "success":    false,
      "error_code": "...",
      "retryable":  true
    }
"""

from contextlib import nullcontext
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request

from api.knowledge_web_profile import require_profile_or_501
from api.schemas_knowledge_web import CrawlRequest, CrawlResponse
from auth_middleware import get_current_user
from auth_rbac import check_knowledge_write_permission
from autobot_shared.logging_manager import get_logger
from knowledge.connectors.claim import new_tally
from knowledge.connectors.models import ConnectorConfig
from knowledge.connectors.web_crawler import WebCrawlerConnector
from knowledge.write_scope import caller_write_scope_for
from web_fetch import FetchResult, RenderMode

logger = get_logger(__name__)

# #16375: mounted with no auth dependency. Owner decision: any signed-in user
# may crawl (#16375 PR discussion) — only the web-research settings mutations
# stay admin-only.
router = APIRouter(dependencies=[Depends(get_current_user)])

_CONNECTOR_ID = "api_crawl"


def _make_connector(request: CrawlRequest) -> WebCrawlerConnector:
    """Instantiate WebCrawlerConnector from a CrawlRequest."""
    cfg = ConnectorConfig(
        connector_id=_CONNECTOR_ID,
        connector_type="web_crawler",
        name="api_crawl",
        config={
            "urls": request.seeds,
            "max_depth": request.max_depth,
            "max_pages": request.max_pages,
            "respect_robots": request.respect_robots,
            "same_origin": request.same_origin,
            "profile": request.profile.value,
        },
    )
    return WebCrawlerConnector(cfg)


def _fetch_results_to_pages(results: List[FetchResult]) -> List[Dict[str, Any]]:
    """Convert FetchResult list to plain-dict page entries for the response."""
    return [
        {
            "url": r.url,
            "markdown": r.markdown,
            "depth": 0,
            "success": r.success,
        }
        for r in results
    ]


@router.post("/crawl", response_model=CrawlResponse, summary="BFS crawl seed URLs and optionally ingest into KB")
async def crawl_url_endpoint(
    request: CrawlRequest,
    http_request: Request = None,  # injected by FastAPI
    current_user: dict = Depends(get_current_user),
) -> CrawlResponse:
    """BFS-crawl *request.seeds* and return the fetched pages.

    Delegates entirely to :class:`knowledge.connectors.web_crawler.WebCrawlerConnector`
    — no BFS or robots logic is duplicated here.

    When ``ingest=True``, each successfully-crawled page is written to the KB
    via the connector's built-in ingest path.  The ``indexed`` field in the
    response reflects whether ingest was requested.

    The ``render`` field is validated to one of the ``RenderMode`` enum values
    but the connector internally uses BS4 for all crawl fetches (single HTTP
    round-trip per URL keeps link extraction and content extraction in sync).
    The field is accepted on the wire for forward-compatibility.
    """
    if request.ingest:  # #18122: storing needs knowledge.write; crawling alone stays open (#16375)
        await check_knowledge_write_permission(http_request, current_user)
    RenderMode(request.render)  # validate enum; surfaced in future connector update
    profile = require_profile_or_501(request.profile)

    connector = _make_connector(request)
    tally = new_tally(_CONNECTOR_ID)
    try:
        # #18122: what is stored belongs to the caller, private.
        with caller_write_scope_for(current_user) if request.ingest else nullcontext():
            results: List[FetchResult] = await connector.crawl(
                seed_urls=request.seeds,
                max_depth=request.max_depth,
                max_pages=request.max_pages,
                respect_robots=request.respect_robots,
                ingest=request.ingest,
                same_origin=request.same_origin,
                profile=profile,
                **({"sync_result": tally} if request.ingest else {}),
            )
    except Exception as exc:
        logger.error("crawl failed for seeds %s: %s", request.seeds, exc)
        raise HTTPException(
            status_code=502,
            detail={"success": False, "error_code": "crawl_failed", "retryable": True},
        ) from exc

    pages = _fetch_results_to_pages(results)

    # Issue #5136 Phase 4: apply scrape template to each crawled page if requested
    if request.scrape_template_id:
        try:
            from api.scrape_templates import _load_template, _run_template_on_url

            template = await _load_template(request.scrape_template_id)
            if template is None:
                logger.warning(
                    "scrape_template_id %s not found — skipping region extraction", request.scrape_template_id
                )
            else:
                for page in pages:
                    if page.get("success") and page.get("url"):
                        try:
                            region_data = await _run_template_on_url(template, page["url"])
                            page["scrape_regions"] = region_data
                        except Exception as exc:
                            logger.warning("Template run failed for %s: %s", page["url"], exc)
                            page["scrape_regions"] = {}
        except Exception as exc:
            logger.warning("scrape_template integration failed: %s", exc)

    stored = bool(tally.added or tally.duplicates)  # #18122: not merely asked for
    return CrawlResponse(pages=pages, count=len(pages), indexed=stored)
