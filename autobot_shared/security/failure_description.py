# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The description of a failure in credential code: it names the cause, never a value (#19476, #23989).

#18648 pinned handler error logs to the exception class name because an
arbitrary exception text can echo a secret (``RuntimeError("echo <value>")``).
A class name alone left #19476's ``TypeError`` undiagnosable. This keeps the
rule and adds only what cannot carry a value:

* the innermost frame's ``file:line in function`` (source coordinates), and
* the exception message, only for classes whose text describes *types and
  attribute names*, never operand values (``Object of type datetime is not
  JSON serializable``).
"""

from __future__ import annotations

import json
import os
import traceback

from autobot_shared.security.redaction import safe_log_text

#: Messages of these classes name types/attributes, not values.
_MESSAGE_SAFE = (TypeError, AttributeError)

#: The error codes of RFC 6749 (4.1.2.1 and 5.2): fixed words that say why a sign-in server refused.
_OAUTH_ERROR_CODES = frozenset(
    "access_denied invalid_client invalid_grant invalid_request invalid_scope server_error temporarily_unavailable "
    "unauthorized_client unsupported_grant_type unsupported_response_type".split()
)


def describe_failure(exc: BaseException) -> str:
    """Return ``Class[: message] at file:line in func`` for a log line."""
    text = type(exc).__name__
    if type(exc) in _MESSAGE_SAFE:
        text += f": {safe_log_text(exc)}"
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        last = frames[-1]
        text += f" at {os.path.basename(last.filename)}:{last.lineno} in {last.name}"
    return text


def oauth_error_code(answer: str) -> str | None:
    """The standard error code in the field ``error`` of an OAuth refusal; None for any other answer.

    Only the code is for a log: the description beside it may quote what was sent.
    """
    try:
        code = json.loads(answer).get("error")
    except (ValueError, AttributeError):  # not JSON, or not an object
        return None
    return code if isinstance(code, str) and code in _OAUTH_ERROR_CODES else None
