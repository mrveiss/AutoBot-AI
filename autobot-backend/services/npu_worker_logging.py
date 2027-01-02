# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the backend reads and sets an NPU worker's log level, at ``/config/logging`` (#24450).

The setting is signed as pairing is (#16658): the Windows worker takes it from the paired main host only. A worker's
refusal is passed on to the administrator. Requests are egress-checked (#17576): a registered worker is an internal
origin, and httpx follows no redirect.
"""

import json
from typing import Any, Dict

import httpx

from autobot_shared.egress_allowlist import invalidate_internal_origin_cache
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger
from services import npu_worker_routing  # noqa: F401  (registers the paired workers as internal origins)
from services.npu_worker_pairing import pairing_headers
from utils.catalog_http_exceptions import raise_internal_error, raise_invalid_input

logger = get_logger(__name__)

_PATH = "/config/logging"
_TIMEOUT_S = env_float_clamped("AUTOBOT_NPU_LOG_LEVEL_TIMEOUT_SECONDS", 5.0, min_v=0.5, positive_finite=True)
#: Longest part of a worker's own answer repeated to the administrator.
_MAX_WORKER_REASON = 500


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT_S)


def _own_message(response: httpx.Response) -> str:
    """The message the worker itself put in its answer, as ``detail``; empty when it put none there."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return detail[:_MAX_WORKER_REASON] if isinstance(detail, str) else ""


def _answer(response: httpx.Response) -> Dict[str, Any]:
    """The worker's answer; 400 with its reason when it refused, 500 for any other failure."""
    if response.status_code == 404:
        raise_invalid_input("worker", "it is too old to read or set its log level: update it")
    if response.status_code == 200:
        return response.json()
    if response.status_code == 503 and (reason := _own_message(response)):  # it has no key, and says what to do
        raise_invalid_input("worker", f"it refused the request: {reason}")
    if 400 <= response.status_code < 500:
        raise_invalid_input("worker", f"it refused the request: {response.text[:_MAX_WORKER_REASON]}")
    raise_internal_error(f"Worker returned error: {response.status_code}")


async def _pairing_instance(client: httpx.AsyncClient, base: str) -> str:
    """What the worker's requests are signed for; empty for a worker that gives none.

    A worker whose preload failed answers ``/health`` with 503, and gives it all the same.
    """
    url = f"{base}/health"
    await assert_egress_policy(url)
    response = await client.get(url)
    if response.status_code not in (200, 503):
        raise_internal_error(f"Worker returned error: {response.status_code}")
    try:
        health = response.json()
    except ValueError:
        return ""
    return str(health.get("pairing_instance") or "") if isinstance(health, dict) else ""


async def read_worker_log_level(worker_url: str) -> Dict[str, Any]:
    """The level the worker at *worker_url* logs at."""
    url = f"{worker_url.rstrip('/')}{_PATH}"
    invalidate_internal_origin_cache()  # a worker registered a moment ago is not in the cached origins yet
    await assert_egress_policy(url)
    async with _client() as client:
        return _answer(await client.get(url))


async def change_worker_log_level(worker_url: str, level: str) -> Dict[str, Any]:
    """Set the level the worker at *worker_url* logs at."""
    base = worker_url.rstrip("/")
    url = f"{base}{_PATH}"
    body = json.dumps({"level": level}).encode("utf-8")
    invalidate_internal_origin_cache()  # as in read_worker_log_level
    async with _client() as client:
        headers = await pairing_headers(_PATH, body, await _pairing_instance(client, base), method="PUT")
        await assert_egress_policy(url)
        result = _answer(await client.put(url, content=body, headers=headers))
    logger.info("Set log level to %s on the worker at %s", level, base)
    return result
