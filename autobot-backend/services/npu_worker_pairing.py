# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the backend proves itself to a Windows NPU worker when pairing (#16658).

The worker accepts a pairing only when it is signed with the worker's own service
key, which the backend holds as ``service:key:npu-worker``, for the process whose
``pairing_instance`` its ``/health`` gave. A worker older than #16658 gives none and
checks nobody; pairing it still works, and the result says that it must be updated.

The module name avoids the word *auth* on purpose: ``router_auth_enumerator`` takes every
name imported from such a module for a login check.
"""

import secrets
import time
from typing import Any, Dict

import httpx

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.service_signing import NONCE_HEADER, REQUEST_SIGNATURE_HEADER, request_signature
from security.service_auth import ServiceAuthManager
from utils.catalog_http_exceptions import raise_invalid_input, raise_service_unavailable

logger = get_logger(__name__)

#: Service whose key every NPU worker holds (``generate_service_keys.py``).
NPU_WORKER_SERVICE_ID = "npu-worker"

#: Longest part of a worker's own answer repeated to the administrator.
_MAX_WORKER_REASON = 500


async def _npu_worker_key() -> str | None:
    """The NPU workers' service key, or ``None`` when none was generated or it expired."""
    redis = await get_async_redis_client(database="main")
    if redis is None:
        raise_service_unavailable("API_0005", "the service keys cannot be read: Redis is not available")
    return decode_redis_value(await ServiceAuthManager(redis).get_service_key(NPU_WORKER_SERVICE_ID))


async def pairing_headers(path: str, body: bytes, instance: str, method: str = "POST") -> Dict[str, str]:
    """Headers for ``{method} {path}`` on a worker, signed over *body*.

    Args:
        path: Route path on the worker, without a query string.
        body: Exact bytes that will be sent.
        instance: The worker's ``pairing_instance``; empty for a worker that checks nobody, which gets no signature.
        method: HTTP method the request is sent with.

    Raises:
        HTTPException: 400 when the worker needs a signature and there is no key to sign with.
    """
    headers = {"Content-Type": "application/json"}
    if not instance:
        logger.warning("Sending an unsigned request to an NPU worker that gives no pairing_instance: it checks nobody")
        return headers
    key = await _npu_worker_key()
    if not key:
        raise_invalid_input(
            "service_key",
            f"the backend has no service key for '{NPU_WORKER_SERVICE_ID}' (keys expire after 90 days), and this "
            "worker accepts only a signed request. Renew the service keys, copy npu-worker.env to the worker and "
            "try again.",
        )
    timestamp, nonce = int(time.time()), secrets.token_hex(16)
    signature = request_signature(NPU_WORKER_SERVICE_ID, method, instance, path, "", timestamp, nonce, body, key)
    headers.update(
        {
            "X-Service-ID": NPU_WORKER_SERVICE_ID,
            "X-Service-Timestamp": str(timestamp),
            NONCE_HEADER: nonce,
            REQUEST_SIGNATURE_HEADER: signature,
        }
    )
    return headers


def _json_object(response: httpx.Response) -> Dict[str, Any]:
    """The response body as a dict; empty when it is anything else."""
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def paired_device_info(response: httpx.Response) -> Dict[str, Any]:
    """Device info from a worker's answer to ``/pair``.

    Raises:
        HTTPException: 400 with the worker's reason, for an error status and for a 200 that says
            ``success: false`` (a worker already paired with another host answers that way).
    """
    payload = _json_object(response)
    if response.status_code != 200:
        detail = payload.get("detail")
        reason = detail if isinstance(detail, str) else response.text
    elif not payload.get("success", False):
        reason = str(payload.get("message") or "no reason given")
    else:
        return payload.get("device_info") or {}
    raise_invalid_input("worker_url", f"Worker rejected pairing: {reason[:_MAX_WORKER_REASON]}")


def upgrade_notice(instance: str) -> str:
    """Text appended to the pairing result for a worker that does not check its caller; else empty."""
    if instance:
        return ""
    return ". This worker runs an older version that lets anyone on its network re-pair it: update the worker."
