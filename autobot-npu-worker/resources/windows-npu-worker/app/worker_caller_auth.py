# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Only the main host may change this worker (#16658).

``/pair``, ``/unpair`` and ``/model/optimize`` change what the worker trusts or
runs, so each takes :data:`MAIN_HOST_ONLY`: the caller signs the whole request
with the service key this worker already holds for its own calls to the backend
(``utils.backend_telemetry.load_service_credentials``). Without a key on this
machine nobody can be recognised, so the request is refused and the answer says
which file is missing.

The key is read on each such request, not at startup: installing the key file is
enough, the worker need not be restarted.

This module ships inside the standalone Windows package and cannot import
``autobot_shared``. :func:`expected_request_signature` restates
``autobot_shared.service_signing.request_signature``;
``autobot-backend/services/npu_worker_caller_auth_16658_test.py`` holds the two equal.

All NPU workers share one service key. The signature therefore also covers
:data:`INSTANCE`, which ``/health`` publishes: a request captured on its way to one
worker is worth nothing to another, nor to the same worker after a restart. That stops
a listener. Someone who can also answer in a worker's place can still pass a fresh
pairing to another worker, because ``/health`` comes over plain HTTP.
"""

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import time
from typing import Dict

from fastapi import Depends, HTTPException, Request
from worker_settings import config

from utils.backend_telemetry import load_service_credentials

logger = logging.getLogger(__name__)

_DEFAULT_TIMESTAMP_WINDOW = 300


def _timestamp_window() -> int:
    raw = os.environ.get("AUTH_TIMESTAMP_WINDOW", "")  # ssot-config-exempt: NPU worker
    try:
        return int(raw) if raw else _DEFAULT_TIMESTAMP_WINDOW
    except ValueError:
        logger.warning("AUTH_TIMESTAMP_WINDOW is not a number; using %s seconds", _DEFAULT_TIMESTAMP_WINDOW)
        return _DEFAULT_TIMESTAMP_WINDOW


#: Seconds a signed request stays valid; the backend applies the same window to this worker's calls.
TIMESTAMP_WINDOW = _timestamp_window()

#: This process, for the main host to address its signature to. Public, new at every start.
INSTANCE = secrets.token_hex(16)

#: Digits of the longest Unix timestamp accepted; ``int()`` refuses very long ones with an error.
_MAX_TIMESTAMP_DIGITS = 12

_NO_KEY = (
    "This worker has no service key, so it cannot check who is calling. Copy the backend's npu-worker.env "
    "to the worker's service-keys folder and try again."
)
_NOT_SIGNED = (
    "This worker accepts this request only from its main host, signed with the worker's service key. "
    "If the main host sent it, update the main host."
)
_BAD_SIGNATURE = "The signature does not match this worker's service key. Install the backend's current npu-worker.env."
_STALE = "The signed request is outside the allowed time window. Check the clocks of the worker and the main host."
_REPLAYED = "This signed request was already used."

#: Nonces of accepted requests, with the time each stops being valid. Only a correctly signed request adds one.
_used_nonces: Dict[str, float] = {}


def expected_request_signature(
    service_id: str,
    method: str,
    receiver: str,
    path: str,
    query: str,
    timestamp: int,
    nonce: str,
    body: bytes,
    key: str,
) -> str:
    """HMAC-SHA256 over the whole request; must stay equal to ``autobot_shared.service_signing``'s."""
    digest = hashlib.sha256(body).hexdigest()
    message = "\n".join(("request-v1", service_id, method, receiver, path, query, str(timestamp), nonce, digest))
    return hmac.new(key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _refuse(status_code: int, detail: str, request: Request) -> HTTPException:
    logger.warning("Refused %s %s: %s", request.method, request.url.path, detail)
    return HTTPException(status_code=status_code, detail=detail)


def _claim_nonce(nonce: str, now: float) -> bool:
    """Record *nonce*; False when it was used before. Forgets the ones no timestamp could still carry."""
    for used in [n for n, until in _used_nonces.items() if until < now]:
        del _used_nonces[used]
    if nonce in _used_nonces:
        return False
    # A timestamp may lie one window ahead of this clock and then stays valid for one more.
    _used_nonces[nonce] = now + 2 * TIMESTAMP_WINDOW
    return True


async def require_main_host(request: Request) -> None:
    """Let the request through only when the main host signed it: 503 without a key here, else 401."""
    service_id, service_key = await asyncio.to_thread(load_service_credentials, config)
    if not service_id or not service_key:
        raise _refuse(503, _NO_KEY, request)

    nonce = request.headers.get("X-Service-Nonce", "")
    signature = request.headers.get("X-Service-Request-Signature", "")
    raw_timestamp = request.headers.get("X-Service-Timestamp", "")
    readable = raw_timestamp.isascii() and raw_timestamp.isdigit() and len(raw_timestamp) <= _MAX_TIMESTAMP_DIGITS
    if not nonce or not signature or not readable:
        raise _refuse(401, _NOT_SIGNED, request)

    timestamp = int(raw_timestamp)
    expected = expected_request_signature(
        service_id,
        request.method,
        INSTANCE,
        request.url.path,
        request.url.query,
        timestamp,
        nonce,
        await request.body(),
        service_key,
    )
    if not hmac.compare_digest(signature.encode("utf-8"), expected.encode("utf-8")):
        raise _refuse(401, _BAD_SIGNATURE, request)
    now = time.time()
    if abs(now - timestamp) > TIMESTAMP_WINDOW:
        raise _refuse(401, _STALE, request)
    if not _claim_nonce(nonce, now):
        raise _refuse(401, _REPLAYED, request)


#: ``dependencies=`` of every route that changes the worker.
MAIN_HOST_ONLY = [Depends(require_main_host)]
