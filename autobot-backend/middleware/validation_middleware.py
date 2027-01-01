# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Centralised Input Validation Middleware (Issue #3274).

Validates and sanitizes all inbound API requests before they reach route
handlers.  Two complementary checks are applied:

1. **Injection pattern detection** — query-string values and JSON body string
   fields are scanned for SQL injection, command injection, and path-traversal
   patterns.  Any match causes an immediate 400 response.  The one exception is a body field declared in
   ``_UNSCANNED_FIELDS`` (secret values and connector credentials that a route stores, and passwords it only
   hashes or verifies, #24485): the patterns declared for it are not applied.

2. **Size guard** — request bodies larger than ``MAX_BODY_BYTES`` (default 1 MB), except uploads to a
   route with its own limit,
   are rejected with a 413 response, preventing memory exhaustion from crafted
   payloads.

The middleware is intentionally lightweight:

* It only buffers the body once; the buffered bytes are re-injected so that
  downstream handlers see an unmodified ``Request``.
* JSON decode errors are silently ignored — Pydantic / FastAPI provides
  schema-level validation for malformed bodies.
* Validation failures always return ``{"error": ..., "details": ...}`` to
  match the project-wide error format expected by the frontend.

Usage (wired automatically via ``configure_validation`` in
``initialization/middleware.py``):

    from middleware.validation_middleware import ValidationMiddleware
    app.add_middleware(ValidationMiddleware)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Final, Mapping, Sequence

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Maximum body size in bytes that the middleware will buffer (1 MiB).
MAX_BODY_BYTES: Final[int] = 1 * 1024 * 1024

# HTTP methods whose bodies we inspect.
_BODY_METHODS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH"})

# Paths that bypass validation entirely (health probes, OpenAPI docs, static).
_EXEMPT_PREFIXES: Final[tuple[str, ...]] = (
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/static/",
)

# Storage-only paths whose bodies contain already-processed content (AI responses,
# web search results) that legitimately includes shell command patterns.  These paths
# store data — they never execute it — so injection scanning produces false positives
# and blocks saves.  The user-input entry point (/chats/{id}/message) is NOT matched.
_BODY_SCAN_EXEMPT_RE: Final[re.Pattern[str]] = re.compile(r"^/api/chats/[^/]+/save$")

# Multipart routes measured by their own limit (#19712). The 1 MiB cap is for JSON and form bodies;
# a file upload is not read here at all, so it spools to disk rather than into memory. Add a route
# only once it enforces a limit of its own.
_OWN_LIMIT_MULTIPART_RE: Final[re.Pattern[str]] = re.compile(r"^/api/knowledge_base/upload$")
_CHUNK_ROUTE_RE: Final[re.Pattern[str]] = re.compile(r"^/api/knowledge_base/uploads/[^/]+/chunks$")

# ---------------------------------------------------------------------------
# Injection-pattern catalog
# ---------------------------------------------------------------------------

# Each tuple is (human-readable label, compiled pattern).
# Patterns are deliberately conservative: they require common attack-specific
# tokens rather than bare keywords so that benign content is not rejected.
_INJECTION_PATTERNS: Final[Sequence[tuple[str, re.Pattern[str]]]] = (
    # SQL injection — keyword + quote boundary
    (
        "sql_injection",
        re.compile(
            r"(?i)(\b(union\s+select|select\s+\*|drop\s+table|insert\s+into"
            r"|delete\s+from|update\s+\w+\s+set|exec\s*\(|execute\s*\(|xp_cmdshell)\b"
            r"|('|\")\s*(or|and)\s+('|\")?\s*\d+\s*=\s*\d+"
            r"|--\s*$|;\s*--)",
            re.MULTILINE,
        ),
    ),
    # Command injection — shell metacharacters in suspicious combos
    (
        "command_injection",
        re.compile(
            r"(?:;|\||&&|\$\(|`)" r"\s*(?:rm|cat|ls|wget|curl|bash|sh|python|perl|nc|ncat|netcat|chmod|chown)" r"\b",
        ),
    ),
    # Path traversal — encoded or literal directory-traversal sequences
    (
        "path_traversal",
        re.compile(
            r"(?:\.\./|\.\.\\|%2e%2e%2f|%2e%2e/|\.\.%2f|%252e%252e%252f" r"|(?:\.\./){2,})",
            re.IGNORECASE,
        ),
    ),
)


# ---------------------------------------------------------------------------
# Declared fields the pattern check leaves out
# ---------------------------------------------------------------------------

_ALL_PATTERNS: Final[frozenset[str]] = frozenset(label for label, _pattern in _INJECTION_PATTERNS)


@dataclass(frozen=True)
class UnscannedField:
    """One string field of one route's JSON body that some patterns are not applied to.

    ``path`` must match the whole request path. ``field`` is the key path from the top of the body, so a
    field of the same name nested elsewhere, or inside a list, is not this field. ``skipped`` names the
    patterns left out; the others still apply. Declare a field only when its route never runs the text, uses
    it as a path or puts it in a command.
    """

    method: str
    path: re.Pattern[str]
    field: tuple[str, ...]
    skipped: frozenset[str]


_PATH_ID: Final[str] = r"[A-Za-z0-9_-]+"
# The sensitive fields of the connector auth types, each stored encrypted by the write that takes it.
# ``connection_string`` is left checked: it names the host or file that is later opened.
_CONNECTOR_SECRET_KEYS: Final[tuple[str, ...]] = ("token", "key", "password", "client_secret", "refresh_token")


def _declare(method: str, path: str, *field: str) -> UnscannedField:
    """A field no pattern applies to: stored, hashed or verified, and never unquoted command or URL text (#24485)."""
    return UnscannedField(method, re.compile(path), field, _ALL_PATTERNS)


def _connector_credentials(method: str, path: str) -> tuple[UnscannedField, ...]:
    """The sensitive keys of a ``credentials`` object, one declaration each."""
    return tuple(_declare(method, path, "credentials", key) for key in _CONNECTOR_SECRET_KEYS)


_UNSCANNED_FIELDS: Final[tuple[UnscannedField, ...]] = (
    # Secret values
    _declare("POST", r"/api/secrets/", "value"),
    _declare("PUT", rf"/api/secrets/{_PATH_ID}", "value"),
    _declare("POST", r"/api/v2/secrets(?:/system)?", "value"),
    _declare("PUT", rf"/api/v2/secrets/(?:system/)?{_PATH_ID}", "value"),
    _declare("POST", rf"/api/llc/secrets/{_PATH_ID}", "value"),
    _declare("POST", r"/api/user/provider-credentials", "api_key"),
    _declare("POST", r"/api/whatsapp/config", "app_secret"),
    _declare("POST", r"/api/whatsapp/config", "verify_token"),
    # Connector credentials
    *_connector_credentials("POST", r"/api/secrets/"),
    *_connector_credentials("PUT", rf"/api/secrets/{_PATH_ID}"),
    *_connector_credentials("POST", r"/api/mcp/external_servers"),
    *_connector_credentials("PUT", rf"/api/mcp/external_servers/{_PATH_ID}"),
    # Passwords that are only hashed or verified
    _declare("POST", r"/api/auth/login", "password"),
    _declare("POST", r"/api/auth/signup", "password"),
    _declare("POST", r"/api/auth/change-password", "current_password"),
    _declare("POST", r"/api/auth/change-password", "new_password"),
    _declare("POST", r"/api/user-management/users", "password"),
    _declare("POST", rf"/api/user-management/users/{_PATH_ID}/change-password", "current_password"),
    _declare("POST", rf"/api/user-management/users/{_PATH_ID}/change-password", "new_password"),
    _declare("POST", rf"/api/chat/sessions/{_PATH_ID}/share-link", "password"),
    _declare("POST", rf"/api/chat/shared/{_PATH_ID}/access", "password"),
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _is_fully_exempt(path: str) -> bool:
    """Return True when *path* should bypass ALL validation (health probes, docs, static)."""
    return any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES)


def _is_scan_exempt(path: str) -> bool:
    """Return True when *path* should skip injection scanning but NOT the size guard."""
    return bool(_BODY_SCAN_EXEMPT_RE.match(path))


def _is_own_limit_upload(request: Request) -> bool:
    """Multipart to a route that enforces its own limit; any other body to it keeps the cap."""
    if request.method == "PUT" and _CHUNK_ROUTE_RE.match(request.url.path):
        return True  # raw bytes, streamed to disk, each chunk capped by the route (#19713)
    content_type = request.headers.get("content-type", "").lower()
    return content_type.startswith("multipart/form-data") and bool(_OWN_LIMIT_MULTIPART_RE.match(request.url.path))


def _scan_value(value: str, skipped: frozenset[str] = frozenset()) -> str | None:
    """Return the label of the first injection pattern matched, leaving out *skipped*, or None."""
    for label, pattern in _INJECTION_PATTERNS:
        if label not in skipped and pattern.search(value):
            return label
    return None


def _unscanned_fields(method: str, path: str) -> dict[tuple[str, ...], frozenset[str]]:
    """The declared fields of this method and exact path, each with the patterns it leaves out."""
    return {f.field: f.skipped for f in _UNSCANNED_FIELDS if f.method == method and f.path.fullmatch(path)}


def _scan_query_params(request: Request) -> str | None:
    """Scan all query-parameter values; return first matched label or None."""
    for param_value in request.query_params.values():
        label = _scan_value(param_value)
        if label:
            return label
    return None


def _scan_body_strings(
    data: object,
    unscanned: Mapping[tuple[str, ...], frozenset[str]] | None = None,
    position: tuple[str | None, ...] = (),
) -> str | None:
    """
    Recursively scan string leaf-nodes in *data* (dict / list / str).

    *unscanned* maps a key path to the patterns not applied to the string at exactly that path. A list
    item's step is None, which no declared path holds.

    Returns the label of the first injection pattern matched, or None.
    """
    if isinstance(data, str):
        return _scan_value(data, (unscanned or {}).get(position, frozenset()))
    if isinstance(data, dict):
        children = data.items()
    elif isinstance(data, list):
        children = ((None, item) for item in data)
    else:
        return None
    for key, child in children:
        result = _scan_body_strings(child, unscanned, (*position, key))
        if result:
            return result
    return None


def _scan_json_body(request: Request, body_bytes: bytes) -> str | None:
    """Scan a JSON body's strings; None when it is not JSON or nothing matches."""
    if "application/json" not in request.headers.get("content-type", "") or not body_bytes:
        return None
    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None  # Malformed JSON — let FastAPI/Pydantic handle it.
    # scope["path"] is the path the router matches on.
    return _scan_body_strings(payload, _unscanned_fields(request.method, request.scope["path"]))


def _rejection_response(error_type: str, detail: str) -> JSONResponse:
    """Build the standardised 400 rejection JSONResponse."""
    return JSONResponse(
        status_code=400,
        content={"error": error_type, "details": detail},
    )


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class ValidationMiddleware(BaseHTTPMiddleware):
    """Starlette middleware that validates and sanitises inbound API requests.

    Registered via ``app.add_middleware(ValidationMiddleware)`` or through
    ``configure_validation(app)`` in ``initialization/middleware.py``.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        super().__init__(app)
        self._max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path

        # Health probes, docs, and static assets bypass all checks.
        if _is_fully_exempt(path):
            return await call_next(request)

        # Storage-only paths skip injection scanning but still enforce the size
        # guard — a crafted oversized payload must be rejected regardless of path.
        scan_exempt = _is_scan_exempt(path)

        if not scan_exempt:
            # ── Query-parameter scan ─────────────────────────────────────
            label = _scan_query_params(request)
            if label:
                logger.warning(
                    "validation_middleware: %s detected in query params path=%s ip=%s",
                    label,
                    path,
                    request.client.host if request.client else "unknown",
                )
                return _rejection_response(
                    "VALIDATION_ERROR",
                    f"Request rejected: {label} pattern detected in query parameters.",
                )

        # ── Body size guard + optional injection scan (POST / PUT / PATCH) ──
        if request.method in _BODY_METHODS and not _is_own_limit_upload(request):
            body_bytes = await request.body()

            if len(body_bytes) > self._max_body_bytes:
                logger.warning(
                    "validation_middleware: body too large (%d bytes) path=%s",
                    len(body_bytes),
                    path,
                )
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": "PAYLOAD_TOO_LARGE",
                        "details": (f"Request body exceeds the {self._max_body_bytes} byte limit."),
                    },
                )

            label = None if scan_exempt else _scan_json_body(request, body_bytes)
            if label:
                logger.warning(
                    "validation_middleware: %s detected in body path=%s ip=%s",
                    label,
                    path,
                    request.client.host if request.client else "unknown",
                )
                return _rejection_response(
                    "VALIDATION_ERROR",
                    f"Request rejected: {label} pattern detected in request body.",
                )

        return await call_next(request)
