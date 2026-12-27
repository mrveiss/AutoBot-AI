# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Canonical service-to-service request signing.

Holds the HMAC-SHA256 signature formula shared by the caller side
(:func:`sign_request`) and the receiver side
(``security.service_auth.ServiceAuthManager.generate_signature``).

This module depends on nothing but the standard library. That is its
reason to exist: the formula previously lived in
:mod:`autobot_shared.http_client`, which imports ``aiohttp`` at module
level, so every consumer of a pure crypto helper inherited a transport
dependency it never used. Any environment able to verify a signature —
a migration gate, a slim worker, a test job — can now import the helper
without an HTTP stack.
"""

import hashlib
import hmac
from typing import Dict

#: Headers of a body-covering request signature (:func:`request_signature`).
NONCE_HEADER = "X-Service-Nonce"
REQUEST_SIGNATURE_HEADER = "X-Service-Request-Signature"

#: First line of the signed message, so this signature and ``_service_signature`` can never stand in
#: for each other although both use the same key.
REQUEST_SIGNATURE_VERSION = "request-v1"


def _service_signature(
    service_id: str,
    method: str,
    path: str,
    timestamp: int,
    key: str,
) -> str:
    """
    Canonical HMAC-SHA256 signature for service-to-service requests (#12766).

    Single source of truth for the signature computation shared by
    :func:`sign_request` (caller side) and
    ``security.service_auth.ServiceAuthManager.generate_signature``
    (receiver side, ``autobot-backend``) — the two previously duplicated an
    identical ``hmac.new(key, "service_id:method:path:timestamp", sha256)``
    formula. Extracting one helper guarantees they can never silently drift.

    SECURITY: the message format, field order, ``:`` separator, UTF-8
    encoding, and SHA-256 digest MUST NOT change — any edit here changes
    every signature this system has ever produced or verified.

    Args:
        service_id: Caller's service identifier (e.g. ``'main-backend'``).
        method: HTTP method in upper-case (e.g. ``'GET'``, ``'POST'``).
        path: URL path component only (e.g. ``'/api/inference'``).
        timestamp: Unix timestamp (seconds).
        key: 256-bit hex-encoded secret shared between caller and receiver.

    Returns:
        Hex-encoded HMAC-SHA256 signature.
    """
    message = f"{service_id}:{method}:{path}:{timestamp}"
    return hmac.new(
        key.encode(encoding="utf-8"),
        message.encode(encoding="utf-8"),
        hashlib.sha256,
    ).hexdigest()


def service_key_name(service_id: str) -> str:
    """The Redis key (database ``main``) holding *service_id*'s signing key, for writer and verifier alike."""
    return f"service:key:{service_id}"


def sign_request(
    service_id: str,
    service_key: str,
    method: str,
    path: str,
    timestamp: int,
) -> Dict[str, str]:
    """
    Generate HMAC-SHA256 authentication headers for service-to-service requests.

    Produces the three headers that ``ServiceAuthManager.validate_signature``
    expects on the receiving end:

    * ``X-Service-ID``        — caller's service identifier
    * ``X-Service-Signature`` — HMAC-SHA256 over ``service_id:method:path:timestamp``
    * ``X-Service-Timestamp`` — Unix epoch seconds as a decimal string

    This is a pure, synchronous function with no I/O — safe to call from any
    async or sync context.

    Args:
        service_id: This service's identifier (e.g. ``'main-backend'``).
        service_key: 256-bit hex-encoded secret shared with the destination.
        method: HTTP method in upper-case (e.g. ``'GET'``, ``'POST'``).
        path: URL path component only (e.g. ``'/api/inference'``).
        timestamp: Unix timestamp (seconds).  Must be within the receiver's
            replay-attack window (default ±300 s).

    Returns:
        Dict mapping header name → value, ready to merge into request headers.
    """
    signature = _service_signature(service_id, method, path, timestamp, service_key)
    return {
        "X-Service-ID": service_id,
        "X-Service-Signature": signature,
        "X-Service-Timestamp": str(timestamp),
    }


def request_signature(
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
    """HMAC-SHA256 over the whole request: receiver, query string, nonce and body digest too (#16658).

    ``_service_signature`` covers none of those, and its format is fixed. A
    request whose content decides what the receiver does is signed with this one. The standalone
    Windows NPU worker cannot import this module, so ``worker_caller_auth.py`` restates it;
    ``services/npu_worker_caller_auth_16658_test.py`` holds the two equal.

    Args:
        service_id: Service whose key signs the request.
        method: HTTP method in upper-case.
        receiver: Id of the running process the request is for. Receivers may share a key, so this is
            what stops a request captured on its way to one from being replayed to another.
        path: Route path as the receiver declares it (e.g. ``'/pair'``).
        query: Raw query string, empty when there is none.
        timestamp: Unix timestamp (seconds).
        nonce: Value the receiver accepts once.
        body: Raw request body.
        key: Secret shared between caller and receiver.

    Returns:
        Hex-encoded HMAC-SHA256 signature.
    """
    digest = hashlib.sha256(body).hexdigest()
    fields = (REQUEST_SIGNATURE_VERSION, service_id, method, receiver, path, query, str(timestamp), nonce, digest)
    message = "\n".join(fields)
    return hmac.new(key.encode(encoding="utf-8"), message.encode(encoding="utf-8"), hashlib.sha256).hexdigest()


__all__ = [
    "NONCE_HEADER",
    "REQUEST_SIGNATURE_HEADER",
    "REQUEST_SIGNATURE_VERSION",
    "_service_signature",
    "request_signature",
    "service_key_name",
    "sign_request",
]
