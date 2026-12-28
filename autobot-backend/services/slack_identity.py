# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Slack identity a person has proven, resolved server side from their own stored credential (#23307).

A session's remote approval target must name who may answer it. That name is never taken from a request: it is the
``user_id`` Slack's ``auth.test`` returns for the person's own Slack **user** token, which they keep on the secrets
page. A token whose ``auth.test`` carries a ``bot_id`` identifies an app, not a person, so it proves nobody and is
refused. Every failure returns None: no verified identity means no remote target (in-app only).

Only classic Slack user tokens (``xoxp-``) are accepted. A rotating user token (``xoxe.xoxp-``) is refused, because
the stored value would expire and nothing here refreshes it. A caller that must tell "Slack did not answer" from
"the token is not acceptable" uses :func:`confirm_slack_identity`, which raises :class:`SlackUnavailable` for the
former.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Optional

import aiohttp

from autobot_shared.auth import BearerAuth
from autobot_shared.env_utils import env_float_clamped, env_int
from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.slack_api import SLACK_API_BASE
from knowledge.connectors.base import VENDOR_API_EGRESS
from knowledge.connectors.credential_store import get_credential_store
from services.secret_binding import slack_token_version

logger = get_logger(__name__)

_CACHE_KEY_PREFIX = "slack:identity:"
#: How long one ``auth.test`` call may take before it counts as Slack being unreachable.
_AUTH_TEST_TIMEOUT_ENV = "AUTOBOT_SLACK_AUTH_TEST_TIMEOUT_SECONDS"
_AUTH_TEST_TIMEOUT_DEFAULT = 15.0


def auth_test_timeout_seconds() -> float:
    """The ``auth.test`` deadline; 0, a negative, NaN or infinity fall back to the default, never "no deadline"."""
    return env_float_clamped(_AUTH_TEST_TIMEOUT_ENV, _AUTH_TEST_TIMEOUT_DEFAULT, positive_finite=True)


_AUTH_TEST_TIMEOUT_SECONDS = auth_test_timeout_seconds()
#: A Slack user token. A bot token (``xoxb-``) or any other credential is not a person's identity.
_USER_TOKEN_PREFIX = "xoxp-"  # nosec B105  # the Slack token-kind marker, not a credential

#: How long a verified identity is trusted before ``auth.test`` is asked again.
SLACK_IDENTITY_TTL_SECONDS = env_int("AUTOBOT_SLACK_IDENTITY_TTL_SECONDS", 300)


class SlackUnavailable(Exception):
    """Slack, the secret store or the cache could not be asked; nothing is known about the token either way."""


@dataclass(frozen=True)
class SlackIdentity:
    """A Slack person, as Slack itself reported them for the person's own token."""

    team_id: str
    user_id: str
    #: The version of the stored secret this was verified against; any other version means "verify again".
    secret_version: str = ""


#: ``auth.test`` errors that say the token itself is not (or no longer) acceptable. Anything else Slack answers with
#: ``ok: false`` (``ratelimited``, ``internal_error``, ``fatal_error``, ``service_unavailable``, ``request_timeout``,
#: an error not seen before) is Slack's trouble, not a verdict on the token, and must not undo a registration.
#: Checked against Slack's auth.test error table: ``org_login_required`` and ``team_added_to_org`` are a
#: workspace migration in progress, so they are deliberately absent (temporary, not a verdict on the token).
_DEFINITE_AUTH_ERRORS = frozenset(
    {
        "invalid_auth",
        "not_authed",
        "account_inactive",
        "token_revoked",
        "token_expired",
        "no_permission",
        "missing_scope",
        "not_allowed_token_type",
        "team_access_not_granted",
        "access_denied",
        "ekm_access_denied",
        "two_factor_setup_required",
        "enterprise_is_restricted",
    }
)


def _identity_from_body(body: Any) -> Optional[SlackIdentity]:
    """The identity in an ``auth.test`` body; None for a definite refusal; :class:`SlackUnavailable` otherwise."""
    if not isinstance(body, dict):
        raise SlackUnavailable("unreadable auth.test body")
    if body.get("ok") is not True:
        error = body.get("error")
        if isinstance(error, str) and error in _DEFINITE_AUTH_ERRORS:
            logger.warning("Slack refused the token: %s", error)
            return None
        raise SlackUnavailable("auth.test did not succeed")
    if body.get("bot_id"):
        logger.warning("Slack token resolved to a bot, not a person - refused as an approver identity")
        return None
    team_id, user_id = body.get("team_id"), body.get("user_id")
    if not isinstance(team_id, str) or not isinstance(user_id, str) or not team_id or not user_id:
        return None
    return SlackIdentity(team_id=team_id, user_id=user_id)


async def _auth_test(token: str) -> Optional[SlackIdentity]:
    """Ask Slack who *token* belongs to, through the guarded vendor egress.

    None is Slack's definite "not a person we accept". An error, a non-200 or an unreadable body raises
    :class:`SlackUnavailable`: it says nothing about the token.
    """
    try:
        # The deadline covers the whole guarded call: the egress guard's DNS check runs before the request
        # starts, outside what ``ClientTimeout`` bounds.
        async with (
            asyncio.timeout(_AUTH_TEST_TIMEOUT_SECONDS),
            get_http_client().tracked_request(
                "POST",
                f"{SLACK_API_BASE}/auth.test",
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=_AUTH_TEST_TIMEOUT_SECONDS),
                suppress_error_log=True,
                guard_egress=VENDOR_API_EGRESS,
            ) as resp,
        ):
            if resp.status != 200:
                raise SlackUnavailable(f"auth.test answered HTTP {resp.status}")
            return _identity_from_body(await resp.json(content_type=None))
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        raise SlackUnavailable(type(exc).__name__) from exc


async def _read_token(owner_id: str, secret_id: str) -> Optional[str]:
    """The owner's own stored Slack token; None when it is missing, not theirs or not a user token.

    Only "no such secret" and "not yours" are definite. A value that will not decode or decrypt is
    :class:`SlackUnavailable`: the stored bytes being unreadable says nothing about whether the token is valid.
    """
    try:
        creds = await get_credential_store().load(secret_id, {}, BearerAuth, owner_id)
    except KeyError as exc:  # a LookupError subclass, but here a malformed stored value, not "no such secret"
        raise SlackUnavailable(type(exc).__name__) from exc
    except (LookupError, PermissionError) as exc:
        logger.warning("Slack credential %s is not usable for its caller: %s", secret_id, type(exc).__name__)
        return None
    except Exception as exc:  # noqa: BLE001 - bad JSON, a failed decrypt or a store error is not a verdict
        raise SlackUnavailable(type(exc).__name__) from exc
    token = creds.get("token")
    if not isinstance(token, str) or not token.startswith(_USER_TOKEN_PREFIX):
        logger.warning("Secret %s is not a Slack user token - refused as an approver identity", secret_id)
        return None
    return token


def _cache_key(owner_id: str, secret_id: str) -> str:
    """Hash of the pair, so no two different (owner, secret) pairs can share a key however they are spelled.

    The pair is JSON-encoded as a list first: quoting and separators make the encoding injective, which a joined
    string with any separator character is not (that character can appear inside either part).
    """
    digest = hashlib.sha256(json.dumps([owner_id, secret_id]).encode("utf-8")).hexdigest()
    return f"{_CACHE_KEY_PREFIX}{digest}"


def _decode_cached(raw: Any) -> SlackIdentity:
    data = json.loads(raw)
    return SlackIdentity(team_id=data["team_id"], user_id=data["user_id"], secret_version=data["secret_version"])


async def _cache_client() -> Any:
    """The cache's Redis client, or None: a failure to get one means no cache, never a failed verification."""
    try:
        return await get_async_redis_client()
    except Exception as exc:  # noqa: BLE001 - verification proceeds uncached
        logger.warning("Slack identity cache unavailable: %s", type(exc).__name__)
        return None


async def _cached(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    """The cached identity, only while its secret is still there, still the owner's and not rotated since."""
    redis = await _cache_client()
    if redis is None:
        return None
    try:
        raw = await redis.get(_cache_key(owner_id, secret_id))
        identity = _decode_cached(raw) if raw else None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("Ignoring an unreadable cached Slack identity: %s", type(exc).__name__)
        return None
    except Exception as exc:  # noqa: BLE001 - a cache miss is safe, it only costs one auth.test
        logger.warning("Slack identity cache read failed: %s", type(exc).__name__)
        return None
    if identity is None or identity.secret_version != await slack_token_version(owner_id, secret_id):
        return None
    return identity


async def _remember(owner_id: str, secret_id: str, identity: SlackIdentity) -> None:
    redis = await _cache_client()
    if redis is None:
        return
    try:
        payload = json.dumps(
            {"team_id": identity.team_id, "user_id": identity.user_id, "secret_version": identity.secret_version}
        )
        await redis.set(_cache_key(owner_id, secret_id), payload, ex=SLACK_IDENTITY_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - not caching is safe, the next call verifies again
        logger.warning("Slack identity cache write failed: %s", type(exc).__name__)


async def _resolve(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    identity = await _cached(owner_id, secret_id)
    if identity is not None:
        return identity
    version = await slack_token_version(owner_id, secret_id)
    if version is None:
        return None
    if not version:
        raise SlackUnavailable("the secret carries no version to bind a verification to")
    token = await _read_token(owner_id, secret_id)
    if token is None:
        return None
    verified = await _auth_test(token)
    if verified is None:
        return None
    if await slack_token_version(owner_id, secret_id) != version:
        # Never bind a token read at one version to another: the retry verifies the rotated secret from scratch.
        raise SlackUnavailable("the secret changed while it was being verified")
    identity = SlackIdentity(verified.team_id, verified.user_id, version)
    await _remember(owner_id, secret_id, identity)
    return identity


async def confirm_slack_identity(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    """The Slack person *owner_id*'s stored token *secret_id* proves, else None; raises when it cannot be told.

    The credential store releases a secret only to its own owner, so one person's token can never vouch for another.
    A cached answer is used only while the secret's version is unchanged, so a token revoked at Slack stops being
    confirmed once the cache entry (``AUTOBOT_SLACK_IDENTITY_TTL_SECONDS``) has expired. The version is read
    **before** the token, so a rotation racing the read leaves a version older than the token and the next use
    verifies again.

    Returns None for a definite refusal (no such secret, not the caller's, not a user token, a bot, ``ok: false``).
    Raises :class:`SlackUnavailable` when the answer could not be obtained.
    """
    if not owner_id or not secret_id:
        return None
    try:
        return await _resolve(owner_id, secret_id)
    except SlackUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - anything unexpected is "could not be told", never "refused"
        raise SlackUnavailable(type(exc).__name__) from exc


async def verified_slack_identity(owner_id: str, secret_id: str) -> Optional[SlackIdentity]:
    """:func:`confirm_slack_identity` that fails closed: None when refused **or** when it could not be told."""
    try:
        return await confirm_slack_identity(owner_id, secret_id)
    except SlackUnavailable as exc:
        logger.warning("Slack identity could not be verified: %s", exc)
        return None
