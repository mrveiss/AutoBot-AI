# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
POST /knowledge/extract — Schema-driven structured data extraction from a URL.

Issue #7405: Round 3 of the unified web-research epic (#7396).

Fetches a URL via :class:`web_fetch.WebFetcher`, strips script blocks as a
prompt-injection guard, calls the LLM gateway in structured-output mode, and
validates the response against the caller-supplied JSON Schema.

API contract::

    POST /knowledge/extract
    {
      "url":    "https://...",
      "schema": { /* JSON Schema draft 2020-12 */ },
      "render": "auto" | "fast" | "playwright",  # default: "auto"
      "ingest": true | false                       # default: false
    }

    200 OK::
    {
      "url": "https://...",
      "data": { /* extracted structured data */ },
      "schema_valid": true
    }

    422 (schema validation failure)::
    {
      "success": false,
      "error_code": "schema_invalid",
      "details": "..."
    }

    502 (fetch failure)::
    {
      "success": false,
      "error_code": "fetch_failed",
      "retryable": true
    }
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_knowledge_web import ExtractPageRequest, ExtractResponse
from auth_middleware import get_current_user
from auth_rbac import check_knowledge_write_permission
from autobot_shared.logging_manager import get_logger
from web_fetch.extractors import InspectedPage, extract_with_page
from web_fetch.ingest import ingest_markdown

logger = get_logger(__name__)

# #16375: mounted with no auth dependency. Owner decision: any signed-in user
# may extract — only the web-research settings mutations stay admin-only.
router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("/extract", response_model=ExtractResponse, summary="Extract structured data from a URL via LLM")
async def extract_url_endpoint(
    request: ExtractPageRequest,
    http_request: Request = None,  # injected by FastAPI
    current_user: dict = Depends(get_current_user),
) -> ExtractResponse:
    """Fetch *request.url* and extract structured data matching *request.json_schema*.

    The LLM gateway is called with ``structured_output=True`` so the model
    returns JSON.  The response is validated against the caller-supplied JSON
    Schema using ``jsonschema.Draft202012Validator``.

    When ``ingest=True``, the page markdown that was inspected (not the extracted
    data) is indexed into ChromaDB; only a page the firewall passed is stored.
    """
    if request.ingest:  # #18122: storing needs knowledge.write; extracting alone stays open (#16375)
        await check_knowledge_write_permission(http_request, current_user)
    try:
        result, page = await extract_with_page(
            url=request.url,
            schema=request.json_schema,
            render=request.render,
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=502,
            detail={"success": False, "error_code": "fetch_failed", "retryable": True, "details": str(exc)},
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"success": False, "error_code": "schema_invalid", "details": str(exc)},
        )

    if request.ingest:
        await _maybe_ingest(page)

    return ExtractResponse(url=result["url"], data=result["data"], schema_valid=result["schema_valid"])


async def _maybe_ingest(page: InspectedPage) -> None:
    """Index the page text extraction already inspected (non-fatal); nothing is fetched again."""
    if page.markdown is None:
        logger.warning("extract ingest skipped for %s: the firewall did not pass the page (#23706)", page.url)
        return
    try:
        if page.markdown:
            await ingest_markdown(page.url, page.markdown, page.title)
    except Exception as exc:
        logger.warning("extract ingest failed for %s: %s", page.url, exc)


def _create_extract_mcp_tool() -> Dict[str, Any]:
    """Return the MCP tool descriptor for the extract endpoint."""
    return {
        "name": "extract_structured_data",
        "description": (
            "Fetch a URL and extract structured data matching a JSON Schema via LLM. "
            "Strips script blocks before calling the LLM (prompt-injection guard). "
            "Returns validated JSON matching the supplied schema."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Absolute URL to fetch"},
                "schema": {"type": "object", "description": "JSON Schema (draft 2020-12) for the output"},
                "render": {
                    "type": "string",
                    "enum": ["auto", "fast", "playwright"],
                    "default": "auto",
                    "description": "Render mode",
                },
                "ingest": {
                    "type": "boolean",
                    "default": False,
                    "description": "Index the inspected page markdown into ChromaDB",
                },
            },
            "required": ["url", "schema"],
        },
    }
