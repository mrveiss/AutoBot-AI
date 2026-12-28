# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A server-stamped, single-use grant: a person approved THIS exact bridge call (Issue #23347).

An MCP bridge that guards a destructive tool of its own (the Redis bridge's ``APPROVAL_REQUIRED`` tools) must
not take the model's word that a person said yes -- a tool argument is the model's to set. The dispatcher mints
this grant only for a call the AI line's person-approval already covered, and the bridge accepts nothing else.

The grant is ``<expiry>.<jti>.<mac>``. The MAC binds the tool, the canonical arguments, the expiry, a random
jti, the verified user and the chat session, and is keyed like the AI-line fingerprint
(``services.ai_line_enforcement.shown_call_fingerprint``, domain-separated by purpose), so neither the model nor
an API caller can compute one, and one minted for a call is not valid for any other call, user or session. The
bridge spends the MAC once in Redis (``SET NX EX``), so a captured header cannot be replayed: this is a
single-use token ledger, not a request-rate limiter. Anything missing, malformed, expired, mismatched, already
spent or unreachable is simply not a grant: the bridge refuses (fail closed).
"""

import json
import secrets
import time
from typing import Any, Mapping, Optional

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.security.constant_time import secure_compare

logger = get_logger(__name__)

#: The headers the dispatcher stamps on the bridge request. Only the dispatcher can fill the grant validly.
GRANT_HEADER = "X-AutoBot-Approval-Grant"
GRANT_SESSION_HEADER = "X-AutoBot-Approval-Session"
#: Only the in-process route of these bridges receives a grant: they are the ones whose router redeems it.
GRANT_BRIDGES = frozenset({"redis_mcp"})
#: Why a person-approved call with no verified user gets no grant; the dispatcher returns it to the caller.
UNBOUND_REFUSAL = "Approved call refused: it carries no verified user, so no approval grant can be issued"
#: How long a minted grant stays valid: long enough to cover the one bridge round trip it was minted for.
GRANT_TTL_SECONDS = env_int("AUTOBOT_MCP_APPROVAL_GRANT_TTL_SECONDS", 30)
_PURPOSE = "mcp-approval-grant"
_SPENT_KEY_PREFIX = "mcp_approval_grant:spent:"


def _canonical(arguments: Mapping[str, Any]) -> dict:
    """The JSON form of *arguments*: what the bridge receives, so mint and verify MAC the same thing."""
    return json.loads(json.dumps(dict(arguments or {}), default=str, sort_keys=True))


def _mac(tool_name: str, arguments: Mapping[str, Any], expires: int, jti: str, user_id: str, session_id: str) -> str:
    from services.ai_line_enforcement import shown_call_fingerprint

    bound = {
        "expires": expires,
        "jti": jti,
        "user": str(user_id or ""),
        "session": str(session_id or ""),
        "arguments": _canonical(arguments),
    }
    return shown_call_fingerprint(f"{_PURPOSE}:{tool_name}", bound)


def _key_is_configured() -> bool:
    from services.ai_line_enforcement import fingerprint_key_is_configured

    if fingerprint_key_is_configured():
        return True
    logger.error(
        "AUTOBOT_JWT_SECRET (and SECRET_KEY) are unset: MCP approval grants cannot be minted or checked "
        "(a per-process key would refuse every approved call across workers); refusing"
    )
    return False


def grant_refusal(bridge: str, user_id: Optional[str]) -> Optional[str]:
    """Why a person-approved call to *bridge* can get no grant: it has no verified user (#23347); else ``None``."""
    return UNBOUND_REFUSAL if bridge in GRANT_BRIDGES and not user_id else None


def mint_grant(
    tool_name: str,
    arguments: Mapping[str, Any],
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    now: Optional[float] = None,
) -> Optional[str]:
    """The grant for exactly this call, user and session; ``None`` (no grant) without a user or a signature."""
    if not user_id:
        logger.warning("MCP approval grant for %r refused: %s", tool_name, UNBOUND_REFUSAL)
        return None
    if not _key_is_configured():
        return None
    expires = int((time.time() if now is None else now) + GRANT_TTL_SECONDS)
    jti = secrets.token_hex(16)
    try:
        mac = _mac(tool_name, arguments, expires, jti, user_id, session_id or "")
    except (TypeError, ValueError) as exc:
        logger.error("MCP approval grant for %r not minted, arguments are not canonical JSON: %s", tool_name, exc)
        return None
    return f"{expires}.{jti}.{mac}"


def _checked_mac(
    token: Any, tool_name: str, arguments: Mapping[str, Any], user_id: str, session_id: str, now: Optional[float]
) -> Optional[str]:
    """The token's MAC when it is an unexpired, untampered grant for exactly this call, user and session."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or not (parts[0].isascii() and parts[0].isdigit()):
        return None
    try:
        expires = int(parts[0])  # raises past the interpreter's integer digit limit
        if expires < (time.time() if now is None else now):
            return None
        expected = _mac(tool_name, arguments, expires, parts[1], user_id or "", session_id or "")
    except (TypeError, ValueError):
        return None
    return parts[2] if secure_compare(parts[2], expected) else None


def grant_is_valid(
    token: Any,
    tool_name: str,
    arguments: Mapping[str, Any],
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    now: Optional[float] = None,
) -> bool:
    """Whether *token* is an unexpired grant for exactly this call, user and session (does not spend it)."""
    if not _key_is_configured():
        return False
    return _checked_mac(token, tool_name, arguments, user_id or "", session_id or "", now) is not None


async def redeem_grant(
    token: Any,
    tool_name: str,
    arguments: Mapping[str, Any],
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> bool:
    """Validate *token* and spend it once: a second redemption, or an unreachable ledger, is refused."""
    if not _key_is_configured():
        return False
    mac = _checked_mac(token, tool_name, arguments, user_id or "", session_id or "", None)
    if mac is None:
        return False
    try:
        redis = await get_async_redis_client()
        if redis is None:
            logger.error("MCP approval grant for %r refused: the single-use ledger is unavailable", tool_name)
            return False
        return bool(await redis.set(f"{_SPENT_KEY_PREFIX}{mac}", "1", nx=True, ex=GRANT_TTL_SECONDS))
    except Exception:  # noqa: BLE001 - an unreachable ledger must refuse, never pass
        logger.exception("MCP approval grant for %r refused: the single-use ledger failed", tool_name)
        return False


def grant_headers(
    tool_name: str, bridge: str, arguments: Mapping[str, Any], user_id: Optional[str], session_id: Optional[str]
) -> dict:
    """The request headers carrying a person-approved call's grant; none for a bridge that does not redeem one."""
    if bridge not in GRANT_BRIDGES:
        return {}
    grant = mint_grant(tool_name, arguments, user_id=user_id, session_id=session_id)
    return {GRANT_HEADER: grant, GRANT_SESSION_HEADER: session_id or ""} if grant else {}
