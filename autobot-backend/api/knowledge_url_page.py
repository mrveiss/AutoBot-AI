# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The fetch behind ``POST /knowledge_base/url``, and what its ingest says of a page that was there (#12419, #18745).

The address is fetched through the SSRF guard: public hosts only (#6533). Redirects are followed, each hop checked and
pinned by itself, up to the guard's hop limit. The whole chain has the time limit of one request, the page it ends at
has the size limit of a web fetch, and only a page, text or JSON is taken. A refusal never carries the text of the
exception behind it.
"""

import asyncio
from urllib.parse import urlparse

import aiohttp
from fastapi import HTTPException

from autobot_shared.http_body import read_limited
from autobot_shared.ssot_config import config
from knowledge.kb_ingest_result import reused_parts, stored_fact_ids
from knowledge.upload_rejections import UploadRejection, UploadRejectionCode
from web_fetch.cache import WEB_FETCH_MAX_BYTES
from web_fetch.content_types import BodyKind, classify_body, decode_body

_TAKEN_TYPES = ["HTML", "text", "JSON"]


async def _web_addresses_only(url: str) -> None:
    """Asked about every hop before it is connected to: a redirect must not leave http and https."""
    from autobot_shared.security.ssrf_guard import SSRFError

    if urlparse(url).scheme not in ("http", "https"):
        raise SSRFError("Only http and https addresses are fetched")


async def _read_final_hop(url: str, seconds: float) -> "tuple[int, bytes, bool, str]":
    """(status, body, longer than the limit, content type) of the page the redirects of *url* end at."""
    # Imported when called, as web_fetch does, so a test replaces the guard in one place.
    from autobot_shared.security.ssrf_guard import pinned_request_with_redirects

    timeout = aiohttp.ClientTimeout(total=seconds)
    async with pinned_request_with_redirects("GET", url, timeout=timeout, hop_check=_web_addresses_only) as response:
        raw, longer = await read_limited(response, WEB_FETCH_MAX_BYTES)
        return response.status, raw, longer, response.headers.get("Content-Type", "")


async def fetch_page(url: str) -> "tuple[str, str, BodyKind]":
    """Return (body, content type, kind) of *url*, or refuse it: 400, 413 too large, 415 not a page or text."""
    seconds = config.timeout.default_request
    try:
        async with asyncio.timeout(seconds):  # the client's own limit starts again at every hop
            status, raw, longer, content_type = await _read_final_hop(url, seconds)
    except ValueError:  # the guard's SSRFError is one: a refused hop, or more hops than its limit
        raise HTTPException(status_code=400, detail="Request failed")
    except (aiohttp.ClientError, TimeoutError):  # the total timeout can end the body read
        raise HTTPException(status_code=400, detail="Failed to fetch URL")

    if status != 200:
        raise HTTPException(status_code=400, detail=f"HTTP {status}")
    if longer:  # a part of a page is not the page
        raise UploadRejection(
            UploadRejectionCode.TOO_LARGE,
            "The page is too large to store.",
            status_code=413,
            max_mb=WEB_FETCH_MAX_BYTES // (1024 * 1024),
        )
    body = decode_body(raw, content_type)
    kind = classify_body(content_type, body)
    if kind is BodyKind.UNSUPPORTED:
        raise UploadRejection(
            UploadRejectionCode.UNSUPPORTED_TYPE,
            "Only web pages, text and JSON can be stored from an address.",
            status_code=415,
            allowed=_TAKEN_TYPES,
        )
    return body, content_type, kind


def already_stored(result: dict) -> bool:
    """Whether every part of an ingest was answered with a fact that was already there."""
    parts = stored_fact_ids(result)
    return bool(parts) and len(reused_parts(result)) >= len(parts)
