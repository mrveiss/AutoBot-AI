# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Role-owner and node-service API methods of :class:`services.slm_client.SLMClient` (#16346).

The backend's Redis service manager used to build its own requests to the SLM: no credential, and a node id taken
from an environment variable that bare-metal installs never set. These methods are the credentialed, egress-guarded
way to ask the SLM which node holds a role and to read or act on that node's services. Like
:mod:`services.slm_deployments` the mixin uses the client's own ``_get_session`` (bearer re-resolved per call) and
``_rest_url`` (the direct-uvicorn vs nginx-prefix decision stays in one place), asserts ``EGRESS_POLICY`` on each URL
and refuses redirects. A non-2xx answer raises ``aiohttp.ClientResponseError`` so a caller can tell a refused
credential (401/403) from a missing node (404) instead of reading both as an empty result.
"""

from __future__ import annotations

import os
from urllib.parse import quote

import aiohttp

from autobot_shared import node_proxy
from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_DEFAULT_REQUEST_TIMEOUT_S = 15.0
_TIMEOUT_RANGE_S = (1.0, 300.0)  # the range registered for AUTOBOT_SLM_REQUEST_TIMEOUT


def _resolve_request_timeout() -> float:
    """Total seconds one request may take, from AUTOBOT_SLM_REQUEST_TIMEOUT, clamped to its registered range.

    Unset, unparsable or non-positive falls back to the default; anything else is clamped, not trusted.
    """
    raw = os.getenv("AUTOBOT_SLM_REQUEST_TIMEOUT")
    if raw is None:
        return _DEFAULT_REQUEST_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not value > 0:  # also NaN
        logger.warning(
            "AUTOBOT_SLM_REQUEST_TIMEOUT=%r is not a positive number; using %ss", raw, _DEFAULT_REQUEST_TIMEOUT_S
        )
        return _DEFAULT_REQUEST_TIMEOUT_S
    return min(max(value, _TIMEOUT_RANGE_S[0]), _TIMEOUT_RANGE_S[1])


SLM_REQUEST_TIMEOUT_S = _resolve_request_timeout()


INTERNAL_KEY_HEADER = "X-Internal-API-Key"


def internal_key_headers() -> dict[str, str]:
    """The machine caller's credential for the SLM's read routes: the internal service key, when configured.

    The service JWT the client mints carries ``service: true`` and no admin claim, so the SLM's session gate
    refuses it by design (#23533); its read routes admit the internal key instead. Nothing is sent without a
    key, never an empty header, so a missing key surfaces as the SLM's 401 and not as a mismatch.
    """
    key = node_proxy.internal_api_key()
    return {INTERNAL_KEY_HEADER: key} if key else {}


class SLMNodeServicesMixin:
    """``get_role_owners`` / ``list_node_services`` / ``node_service_action`` for the SLM client."""

    async def _slm_json(self, method: str, path: str, **kwargs) -> dict:
        session = await self._get_session()
        url = self._rest_url(path)
        await assert_egress_policy(url)
        timeout = aiohttp.ClientTimeout(total=SLM_REQUEST_TIMEOUT_S)
        async with session.request(method, url, allow_redirects=False, timeout=timeout, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def get_role_owners(self) -> dict[str, list[str]]:
        """``role name -> node ids`` that hold it, via GET /api/roles/owners."""
        data = await self._slm_json("GET", "/api/roles/owners", headers=internal_key_headers())
        return data.get("owners", {})

    async def list_node_services(self, node_id: str, search: str | None = None, per_page: int = 50) -> dict:
        """The services the SLM tracks on a node, via GET /api/nodes/{node_id}/services."""
        params = {"per_page": str(per_page)}
        if search:
            params["search"] = search
        path = f"/api/nodes/{quote(node_id, safe='')}/services"
        return await self._slm_json("GET", path, params=params, headers=internal_key_headers())

    async def node_service_action(self, node_id: str, service_name: str, action: str) -> dict:
        """Start, stop or restart a node's service, via POST /api/nodes/{node_id}/services/{name}/{action}."""
        path = f"/api/nodes/{quote(node_id, safe='')}/services/{quote(service_name, safe='')}/{quote(action, safe='')}"
        return await self._slm_json("POST", path)
