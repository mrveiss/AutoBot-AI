# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The guarded transport of the HTTP client MCP bridge (#17827), split out of ``http_client_mcp.py``.

Every redirect hop goes through the shared guarded fetch; this module only adapts it to the bridge (request
body kwargs, the in-flight counter) and holds no destination policy of its own: the caller passes its
allowlist as ``hop_check``.
"""

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict

import aiohttp
from yarl import URL

from autobot_shared.http_client import get_http_client
from autobot_shared.security.ssrf_guard import HopCheck, pinned_request_with_redirects
from type_defs.common import JSONObject


def build_body_kwargs(json_body: JSONObject | None, form_data: Dict[str, str] | None) -> Dict[str, Any]:
    """The ``json=``/``data=`` kwargs for the request, if any (#17827: the guarded fetch owns the rest)."""
    body_kwargs: Dict[str, Any] = {}
    if json_body:
        body_kwargs["json"] = json_body
    if form_data:
        body_kwargs["data"] = form_data
    return body_kwargs


def prepare_request_target(
    headers: Dict[str, str] | None, url: str, params: Dict[str, str] | None
) -> tuple[Dict[str, str], str]:
    """The request headers (default User-Agent added) and the target URL with ``params`` merged in."""
    request_headers = headers or {}
    if "User-Agent" not in request_headers:
        request_headers["User-Agent"] = "AutoBot-HTTP-Client/1.0"

    # encoded=True: the URL is already percent-encoded, so yarl must not re-quote it (the allowlist check
    # and the connection then see the same bytes).
    target = str(URL(url, encoded=True).update_query(params)) if params else url
    return request_headers, target


@asynccontextmanager
async def guarded_request(
    method: str,
    target: str,
    headers: Dict[str, str],
    timeout: int,
    body_kwargs: Dict[str, Any],
    *,
    hop_check: HopCheck,
    max_redirects: int,
) -> AsyncIterator[aiohttp.ClientResponse]:
    """The guarded fetch (#17827: every hop re-checked), counted in-flight so a pool resize cannot close it (#12119)."""
    http_client = get_http_client()
    await http_client.increment_active()
    try:
        async with pinned_request_with_redirects(
            method,
            target,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            max_redirects=max_redirects,
            ssl=True,  # Enforce SSL verification
            hop_check=hop_check,
            trust_internal=True,
            body=body_kwargs,
        ) as response:
            yield response
    finally:
        await http_client.decrement_active()
