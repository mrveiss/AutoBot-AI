# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the backend reads and sets an NPU worker's log level, at ``/config/logging`` (#24450).

The setting is signed as pairing is (#16658): the Windows worker takes it from the paired main host only. A worker's
refusal is passed on to the administrator.
"""

import json
from typing import Any, Dict

import httpx

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from services.npu_worker_pairing import pairing_headers
from utils.catalog_http_exceptions import raise_internal_error, raise_invalid_input

logger = get_logger(__name__)

_PATH = "/config/logging"
_TIMEOUT_S = env_float_clamped("AUTOBOT_NPU_LOG_LEVEL_TIMEOUT_SECONDS", 5.0, min_v=0.5)
#: Longest part of a worker's own answer repeated to the administrator.
_MAX_WORKER_REASON = 500


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT_S)


def _answer(response: httpx.Response) -> Dict[str, Any]:
    """The worker's answer; 400 with its reason when it refused, 500 for any other failure."""
    if response.status_code == 200:
        return response.json()
    if 400 <= response.status_code < 500:
        raise_invalid_input("worker", f"it refused the request: {response.text[:_MAX_WORKER_REASON]}")
    raise_internal_error(f"Worker returned error: {response.status_code}")


async def read_worker_log_level(worker_url: str) -> Dict[str, Any]:
    """The level the worker at *worker_url* logs at."""
    async with _client() as client:
        # pending #18257: node-registry provider / admin-only pairing to a registered node
        return _answer(await client.get(f"{worker_url.rstrip('/')}{_PATH}"))


async def change_worker_log_level(worker_url: str, level: str) -> Dict[str, Any]:
    """Set the level the worker at *worker_url* logs at."""
    base = worker_url.rstrip("/")
    body = json.dumps({"level": level}).encode("utf-8")
    async with _client() as client:
        # pending #18257: node-registry provider / admin-only pairing to a registered node
        health = _answer(await client.get(f"{base}/health"))
        headers = await pairing_headers(_PATH, body, str(health.get("pairing_instance") or ""), method="PUT")
        result = _answer(await client.put(f"{base}{_PATH}", content=body, headers=headers))
    logger.info("Set log level to %s on the worker at %s", level, base)
    return result
