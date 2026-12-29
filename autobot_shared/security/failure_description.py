# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The description of a failure in credential code: it names the cause, never a value (#19476, #23989).

#18648 pinned handler error logs to the exception class name because an
arbitrary exception text can echo a secret (``RuntimeError("echo <value>")``).
A class name alone left #19476's ``TypeError`` undiagnosable. This keeps the
rule and adds:

* the innermost frame's ``file:line in function`` (source coordinates),
* for a failed system or TLS call, the fixed name of its reason
  (``ECONNREFUSED``, ``CERTIFICATE_VERIFY_FAILED``), never its text, and
* the message of a ``TypeError`` or an ``AttributeError``. Python's own texts
  for these name types and attributes (``Object of type datetime is not JSON
  serializable``). Code that raises one itself can write anything there, so
  the message goes through ``safe_log_text``, which masks the shapes it knows
  and no others. Do not put a value into such a text.
"""

from __future__ import annotations

import errno
import json
import os
import ssl
import traceback
from typing import Any
from urllib.parse import urlsplit

from autobot_shared.security.redaction import safe_log_text

#: Python's own messages of these classes name types and attributes; see the module text for the others.
_MESSAGE_SAFE = (TypeError, AttributeError)

#: The error codes of RFC 6749 (4.1.2.1 and 5.2): fixed words that say why a sign-in server refused.
_OAUTH_ERROR_CODES = frozenset(
    "access_denied invalid_client invalid_grant invalid_request invalid_scope server_error temporarily_unavailable "
    "unauthorized_client unsupported_grant_type unsupported_response_type".split()
)


def _system_reason(exc: BaseException) -> str:
    """The fixed name of a system or TLS call's reason; empty when there is none. ``aiohttp`` wraps the call's error."""
    cause = getattr(exc, "os_error", exc)
    if isinstance(cause, ssl.SSLError):  # its number is OpenSSL's own, not the system's
        reason = getattr(cause, "reason", None)  # only OpenSSL's own errors have one
        return reason if isinstance(reason, str) and reason.isidentifier() else ""
    number = cause.errno if isinstance(cause, OSError) else None
    return errno.errorcode.get(number, "") if number else ""


def describe_failure(exc: BaseException) -> str:
    """Return ``Class[ (REASON)][: message] at file:line in func`` for a log line."""
    text = type(exc).__name__
    if reason := _system_reason(exc):
        text += f" ({reason})"
    if type(exc) in _MESSAGE_SAFE:
        text += f": {safe_log_text(exc)}"
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        last = frames[-1]
        text += f" at {os.path.basename(last.filename)}:{last.lineno} in {last.name}"
    return text


def describe_failed_request(method: str, url: object, exc: BaseException) -> str:
    """Return ``METHOD host[:port]: failure``.

    The rest of an address may hold a token, and the client's error may quote it.
    """
    return f"{method} {safe_log_text(_host_of(str(url)) or 'unknown host')}: {describe_failure(exc)}"


async def keep_failed_address(_session: object, context: Any, params: Any) -> None:
    """``aiohttp`` hook ``on_request_exception``: put the address that failed into the request's ``trace_request_ctx``.

    It is the address the client was asking then: after a redirect that is another one than the caller gave.
    """
    if context.trace_request_ctx is not None:  # None: the caller of the session did not ask for it
        context.trace_request_ctx["url"] = params.url


def _host_of(address: str) -> str:
    """The host and port of *address*; empty for a text that is no address, or whose host may be a credential."""
    try:
        parts = urlsplit(address)
        host, port = parts.hostname or "", parts.port
    except ValueError:  # not an address, or a port that is not a number
        return ""
    # A credential with an unquoted "/", "?" or "#" ends the host too early: https://user:pa/ss@example.com
    cut_short = "@" in f"{parts.path}{parts.query}{parts.fragment}" and "." not in host
    return "" if cut_short else f"{host}:{port}" if port else host


def oauth_error_code(answer: str) -> str | None:
    """The standard error code in the field ``error`` of an OAuth refusal; None for any other answer.

    Only the code is for a log: the description beside it may quote what was sent.
    """
    try:
        code = json.loads(answer).get("error")
    except (ValueError, AttributeError):  # not JSON, or not an object
        return None
    return code if isinstance(code, str) and code in _OAUTH_ERROR_CODES else None
