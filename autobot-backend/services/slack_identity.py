# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Slack identity a person has proven, resolved server side from their own stored credential (#23307).

A session's remote approval target must name who may answer it. That name is never taken from a request: it is the
``user_id`` Slack's ``auth.test`` returns for the person's own Slack **user** token, which they keep on the secrets
page. A token whose ``auth.test`` carries a ``bot_id`` identifies an app, not a person, so it proves nobody and is
refused. Every failure returns None: no verified identity means no remote target (in-app only).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

from autobot_shared.auth import BearerAuth
from autobot_shared.env_utils import env_int
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from knowledge.connectors.base import VENDOR_API_EGRESS
from knowledge.connectors.credential_store import get_credential_store
from knowledge.connectors.slack import _SLACK_API_BASE

logger = get_logger(__name__)

_CACHE_KEY_PREFIX = "slack:identity:"
_AUTH_TEST_TIMEOUT_SECONDS = 15.0

#: How long a verified identity is trusted before ``auth.test`` is asked again.
SLACK_IDENTITY_TTL_SECONDS = env_int("AUTOBOT_SLACK_IDENTITY_TTL_SECONDS", 300)


@dataclass(frozen=True)
class SlackIdentity:
    """A Slack person, as Slack itself reported them for the person's own token."""

    team_id: str
    user_id: str


def _identity_from_body(body: Any) -> Optional[SlackIdentity]:
    """The identity in an ``auth.test`` body, or None unless it is a successful, non-bot answer."""
    if not isinstance(body, dict) or body.get("ok") is not True:
        return None
    if body.get("bot_id"):
        logger.warning("Slack token resolved to a bot, not a person - refused as an approver identity")
        return None
    team_id, user_id = body.get("team_id"), body.get("user_id")
    if not isinstance(team_id, str) or not isinstance(user_id, str) or not team_id or not user_id:
        return None
    return SlackIdentity(team_id=team_id, user_id=user_id)


async def _auth_test(token: str) -> Optional[SlackIdentity]:
    """Ask Slack who *token* belongs to, through the guarded vendor egress."""
    try:
        async with get_http_client().tracked_request(
            "POST",
            f"{_SLACK_API_BASE}/auth.test",
            headers={"Authorization": f"Bearer {token}"},
            timeout=aiohttp.ClientTimeout(total=_AUTH_TEST_TIMEOUT_SECONDS),
            suppress_error_log=True,
            guard_egress=VENDOR_API_EGRESS,
        ) as resp:
            if resp.status != 200:
                logger.warning("Slack auth.test answered HTTP %d", resp.status)
                return None
            return _identity_from_body(await resp.json(content_type=None))
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        logger.warning("Slack auth.test failed: %s", exc)
        return None


async def _read_token(owner_id: str, secret_id: str) -> Optional[str]:
    """The owner's own stored Slack token; None when it is missing, not theirs or empty."""
    try:
        creds = await get_credential_store().load(secret_id, {}, BearerAuth, owner_id)
    except (LookupError, PermissionError, ValueError) as exc:
        logger.warning("Slack credential %s is not usable for its caller: %s", secret_id, type(exc).__name__)
        return None
    token = creds.get("token")
    return token if isinstance(token, str) and token else None


def _cache_key(owner_id: str, secret_id: str) -> str:
    return f"{_CACHE_KEY_PREFIX}{owner_id}:{secret_id}"


async def _cached(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    redis = await get_async_redis_client()
    if redis is None:
        return None
    try:
        raw = await redis.get(_cache_key(owner_id, secret_id))
        if not raw:
            return None
        data = json.loads(raw)
        return SlackIdentity(team_id=data["team_id"], user_id=data["user_id"])
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("Ignoring an unreadable cached Slack identity: %s", type(exc).__name__)
        return None
    except Exception as exc:  # noqa: BLE001 - a cache miss is safe, it only costs one auth.test
        logger.error("Slack identity cache read failed: %s", exc)
        return None


async def _remember(owner_id: str, secret_id: str, identity: SlackIdentity) -> None:
    redis = await get_async_redis_client()
    if redis is None:
        return
    try:
        payload = json.dumps({"team_id": identity.team_id, "user_id": identity.user_id})
        await redis.set(_cache_key(owner_id, secret_id), payload, ex=SLACK_IDENTITY_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - not caching is safe, the next call verifies again
        logger.error("Slack identity cache write failed: %s", exc)


async def verified_slack_identity(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    """The Slack person *owner_id*'s stored token *secret_id* proves, else None.

    The credential store releases a secret only to its own owner, so one person's token can never vouch for another.
    """
    if not owner_id or not secret_id:
        return None
    identity = await _cached(owner_id, secret_id)
    if identity is not None:
        return identity
    token = await _read_token(owner_id, secret_id)
    if token is None:
        return None
    identity = await _auth_test(token)
    if identity is not None:
        await _remember(owner_id, secret_id, identity)
    return identity
