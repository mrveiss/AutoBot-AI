# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A server-stamped grant: a person approved THIS exact bridge call (Issue #23347).

An MCP bridge that guards a destructive tool of its own (the Redis bridge's ``APPROVAL_REQUIRED`` tools) must
not take the model's word that a person said yes -- a tool argument is the model's to set. The dispatcher mints
this grant only for a call the AI line's person-approval already covered, and the bridge accepts nothing else.

The grant is an HMAC bound to the raw call (tool + arguments) and an expiry, keyed like the AI-line fingerprint
(``services.ai_line_enforcement.shown_call_fingerprint``, domain-separated by purpose), so neither the model nor an
API caller can compute one, and one minted for a call is not valid for any other. A missing, malformed, expired or
mismatched grant is simply not a grant: the bridge refuses (fail closed).
"""

import hmac
import os
import time
from typing import Any, Mapping, Optional

#: The header the dispatcher stamps on the bridge request. Only the dispatcher can fill it with a valid value.
GRANT_HEADER = "X-AutoBot-Approval-Grant"
#: How long a minted grant stays valid: long enough to cover the one bridge round trip it was minted for.
GRANT_TTL_SECONDS = int(os.environ.get("AUTOBOT_MCP_APPROVAL_GRANT_TTL_SECONDS", "30"))
_PURPOSE = "mcp-approval-grant"


def _mac(tool_name: str, arguments: Mapping[str, Any], expires: int) -> str:
    from services.ai_line_enforcement import shown_call_fingerprint

    return shown_call_fingerprint(f"{_PURPOSE}:{tool_name}", {"expires": expires, "arguments": dict(arguments or {})})


def mint_grant(tool_name: str, arguments: Mapping[str, Any], now: Optional[float] = None) -> str:
    """The grant for exactly this call, valid for ``GRANT_TTL_SECONDS``: ``<expiry>.<mac>``."""
    expires = int((time.time() if now is None else now) + GRANT_TTL_SECONDS)
    return f"{expires}.{_mac(tool_name, arguments, expires)}"


def grant_is_valid(token: Any, tool_name: str, arguments: Mapping[str, Any], now: Optional[float] = None) -> bool:
    """Whether *token* is an unexpired grant for exactly this tool and these arguments. Anything else is False."""
    if not isinstance(token, str) or "." not in token:
        return False
    stamp, _, mac = token.partition(".")
    if not stamp.isdigit() or int(stamp) < (time.time() if now is None else now):
        return False
    return hmac.compare_digest(mac, _mac(tool_name, arguments, int(stamp)))
