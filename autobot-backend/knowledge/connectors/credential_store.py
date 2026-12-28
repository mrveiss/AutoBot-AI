# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
ConnectorCredentialStore — ADR-007 credential isolation shim.

Bridges ConnectorConfig ↔ SecretsService so that sensitive auth fields
(tokens, keys, passwords) are encrypted at rest and never written to Redis.
"""

import asyncio
import contextlib
import functools
import hashlib
import json
import os
import time
import uuid
from datetime import timedelta

from autobot_shared.env_utils import env_flag, env_float_clamped
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.status_enums import SecretType
from autobot_shared.time_utils import now_utc, parse_utc_iso
from knowledge.connectors.oauth_bundle import OAuthBundleMixin, pinned_token_connector, require_public_https_url
from services.credential_read import load_imported_credential
from services.credential_write import connector_secret_name, delete_credential_from_vault, mirror_credential_to_vault

logger = get_logger(__name__)

# Vault cutover flags (#10088 Task 3c-2; defaults flipped ON by #22629): the vault envelope store is canonical.
# READ tries the vault first (legacy id matched via the ``imported_from_sqlite`` marker), then falls back to the
# legacy SQLite row for a credential not yet migrated. WRITE mirrors every write into the vault. ``false`` is an
# operator rollback only. Legacy rows reach the vault only via ``services.connector_vault_import_action``.
VAULT_READ_ENV, VAULT_WRITE_ENV = "AUTOBOT_SECRETS_UNIFIED_READ", "AUTOBOT_SECRETS_UNIFIED_WRITE"


def _vault_read_enabled() -> bool:
    return env_flag(VAULT_READ_ENV, default=True)


def _vault_write_enabled() -> bool:
    return env_flag(VAULT_WRITE_ENV, default=True)


_AUTH_TYPE_TO_SECRET_TYPE: dict = {
    "OAuthRefreshAuth": "connector_oauth_token",
    "BearerAuth": "connector_api_key",
    "ApiKeyAuth": "connector_api_key",
    "BasicAuth": "connector_password",
    "ConnectionStringAuth": "connector_password",
}

# Refresh an OAuth access token this many seconds before its stated expiry, so
# in-flight requests never race a hard expiry. Not a cache TTL — a safety skew.
ACCESS_TOKEN_REFRESH_SKEW_SECONDS = 60

# #13627: per-credential refresh serialization.
#
# Both windows are derived from the token endpoint's own timeout, not picked
# independently. A lease TTL equal to that timeout expires *during* a slow
# refresh, a second caller wins SET NX, and both POST the same rotating token —
# which is this bug, unchanged. Likewise a wait shorter than the refresh makes
# every loser raise while the winner is still working correctly.
_REFRESH_LOCK_PREFIX = "connector:oauth:refresh:"


def _refresh_lock_key(secret_id: str) -> str:
    """Redis key for the per-credential refresh lease (#13627).

    Hashes the id rather than embedding it. Two reasons, both real: a credential
    identifier does not belong in a Redis keyspace that anyone with KEYS access
    can enumerate, and passing it into ``LeaderLease`` makes that module's own
    log lines taint-reachable from a credential. A stable digest serialises
    exactly as well.
    """
    # usedforsecurity=False states the intent precisely: this digest is a
    # namespacing device for a Redis key, not a security control. Nothing is
    # authenticated or authorised by it, and it is never reversed or compared
    # against a stored hash — collision resistance is all that is required, and
    # only to keep two credentials from sharing a lease.
    digest = hashlib.sha256(secret_id.encode("utf-8"), usedforsecurity=False).hexdigest()
    return _REFRESH_LOCK_PREFIX + digest[:32]


_REFRESH_DB = "knowledge"


def _token_timeout_s() -> float:
    """The token endpoint's HTTP timeout — the floor for every window below."""
    try:
        from knowledge.connectors.oauth_flow import _TOKEN_REQUEST_TIMEOUT

        return float(_TOKEN_REQUEST_TIMEOUT)
    except Exception:
        return 30.0


def _derived_lock_ttl_ms() -> int:
    """Three token timeouts: the slowest refresh, plus headroom for the
    surrounding read/decrypt/write."""
    return int(_token_timeout_s() * 3 * 1000)


def _configured_lock_ttl_ms() -> int:
    """The lease TTL, floored so no environment value can disarm the lock (#14238).

    `os.getenv`'s fallback only applies when the variable is UNSET, so an explicit
    ``AUTOBOT_OAUTH_REFRESH_LOCK_TTL_MS=0`` reached ``LeaderLease(ttl_ms=0)`` — a
    lease that has already expired, so a losing caller's takeover succeeds
    immediately and two workers refresh the same token at once. That is the race
    #13627 added this lock to prevent, and a second refresh can invalidate the
    token the first just rotated.

    The floor is the **derived** TTL, not the token timeout alone. The lease is
    held across more than the HTTP call: the response is serialised, written
    through ``run_in_executor`` to the secrets store, and optionally mirrored to
    the vault. A provider answering in 29s -- inside the 30s client timeout, so
    no error and no retry -- would leave a one-timeout lease with nothing left
    for the write, and it could expire before the commit lands. The losing
    caller's takeover would then succeed and both would refresh: the #13627 race
    again, reached through provider latency instead of a hostile config value.

    Consequence, stated plainly: this variable can only ever RAISE the TTL.
    Lowering it below the derivation is the unsafe direction, and that is the
    whole point.

    The poll interval below has been floored against the same class of input
    since it was written; this is the knob where zero has a correctness
    consequence rather than a performance one.
    """
    derived = _derived_lock_ttl_ms()
    raw = os.getenv("AUTOBOT_OAUTH_REFRESH_LOCK_TTL_MS", "").strip()  # ssot-config-exempt: unset -> derived TTL
    if not raw:
        return derived
    try:
        configured = int(raw)
    except ValueError:
        logger.warning(
            "AUTOBOT_OAUTH_REFRESH_LOCK_TTL_MS=%r is not an integer; using the derived %dms",
            raw,
            derived,
        )
        return derived

    floor = derived
    if configured < floor:
        logger.warning(
            "AUTOBOT_OAUTH_REFRESH_LOCK_TTL_MS=%d is below the %dms a refresh needs "
            "(token request timeout plus the store write it is held across). Using %dms.",
            configured,
            floor,
            floor,
        )
        return floor
    return configured


# #17138: computed on first real use, not at module import -- _token_timeout_s()
# (via _configured_lock_ttl_ms()) imports knowledge.connectors.oauth_flow, which
# imports aiohttp at its own module level. A module-level constant would have
# paid for that on every import of this file, including a caller (api.secrets)
# that never performs an OAuth refresh at all. lru_cache keeps the "compute once"
# property these were written for; only WHEN that first computation happens moves.
@functools.lru_cache(maxsize=1)
def _refresh_lock_ttl_ms() -> int:
    return _configured_lock_ttl_ms()


@functools.lru_cache(maxsize=1)
def _refresh_wait_s() -> float:
    """A loser must outwait the lease, or it gives up on a refresh still in progress."""
    return env_float_clamped("AUTOBOT_OAUTH_REFRESH_WAIT_S", 0.0, min_v=(_refresh_lock_ttl_ms() / 1000.0) + 5.0)


@functools.lru_cache(maxsize=1)
def _refresh_poll_s() -> float:
    """Guarded against 0 from the environment, which would busy-loop the executor."""
    return env_float_clamped("AUTOBOT_OAUTH_REFRESH_POLL_S", 0.2, min_v=0.05)


def refresh_lease(secret_id: str) -> LeaderLease:
    """The per-credential refresh lease (#13627). Anything that rewrites a bundle takes THIS one.

    A unique worker id per lease, NOT the default hostname-pid: two leases in one
    process would otherwise share an identity and ``release()``'s "only delete if
    it is still mine" guard would delete the other holder's key.
    """
    return LeaderLease(
        key=_refresh_lock_key(secret_id),
        database=_REFRESH_DB,
        ttl_ms=_refresh_lock_ttl_ms(),
        worker_id=uuid.uuid4().hex,
        label="OAuth refresh",
    )


async def _release_quietly(lease: LeaderLease) -> None:
    """Release without letting cancellation or a Redis blip strand the lease (#13627).

    A bare ``await lease.release()`` in a ``finally`` re-raises ``CancelledError``
    if the request was cancelled mid-refresh, leaving the lease held for its full
    TTL and every other caller waiting it out.
    """
    with contextlib.suppress(Exception):
        await asyncio.shield(lease.release())


class ConnectorCredentialStore(OAuthBundleMixin):
    """Bridges ConnectorConfig ↔ SecretsService for credential isolation (ADR-007).

    All methods are async-safe; the underlying SecretsService calls are
    synchronous and are dispatched via run_in_executor to avoid blocking the
    event loop.
    """

    def __init__(self, secrets_service) -> None:
        self._svc = secrets_service

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def store(
        self,
        connector_id: str,
        owner_id: str,
        auth_cls: type,
        config: dict,
        secret_id: str | None = None,
    ) -> tuple[str, dict]:
        """Extract sensitive fields from config, store them encrypted.

        Returns (secret_id, sanitized_config) where sanitized_config has
        sensitive fields removed.  Raises ValueError when auth_cls has no
        __sensitive_fields__.
        """
        sensitive = self._sensitive_fields(auth_cls)
        creds = {k: v for k, v in config.items() if k in sensitive}
        sanitized = {k: v for k, v in config.items() if k not in sensitive}

        name = connector_secret_name(connector_id)
        secret_type = _AUTH_TYPE_TO_SECRET_TYPE.get(auth_cls.__name__, "connector_api_key")
        value = json.dumps(creds, ensure_ascii=False)
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.create_secret(
                name=name,
                secret_type=secret_type,
                value=value,
                scope="user",
                # BearerAuth and ApiKeyAuth share the secret_type "connector_api_key", so rotate()
                # needs the exact class name to pick the right schema (#16428 security review).
                metadata={"auth_type": auth_cls.__name__},
                created_by=owner_id,
                secret_id=secret_id,  # reserved by a record saved first (#23093)
            ),
        )
        if _vault_write_enabled():
            await mirror_credential_to_vault(result["id"], owner_id, value, name=name, secret_type=secret_type)
        return result["id"], sanitized

    async def load(
        self,
        secret_id: str,
        sanitized_config: dict,
        auth_cls: type,
        owner_id: str,
    ) -> dict:
        """Reconstruct full config by merging decrypted credentials back in.

        Raises PermissionError when owner_id does not match the stored secret.
        Raises LookupError when secret_id is not found or has expired.

        When the vault-read flag is on, the vault envelope store is tried first
        (by the legacy-id marker) and the SQLite store is the fallback.
        """
        secret = None
        if _vault_read_enabled():
            secret = await load_imported_credential(secret_id, owner_id)
        if secret is None:
            secret = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: self._svc.get_secret(
                    secret_id=secret_id,
                    include_value=True,
                    accessed_by=owner_id,
                ),
            )
        if secret is None:
            raise LookupError(f"Credential secret {secret_id!r} not found or expired")

        self._require_owner(secret, secret_id, owner_id)

        creds = json.loads(secret["value"])
        return {**sanitized_config, **creds}

    async def rotate(
        self,
        secret_id: str,
        new_credentials: dict,
        owner_id: str,
    ) -> None:
        """Replace the stored secret value with new_credentials in-place.

        Raises ValueError when the merged bundle doesn't satisfy the auth
        type's schema -- store()'s validation on create() must hold on
        rotation too, or a partial/malformed update persists silently until
        the connector next tries to authenticate with it (#16428 review).
        """
        existing = await asyncio.get_running_loop().run_in_executor(
            None,
            # accessed_by drives the access audit (#13628): rotation decrypts the
            # full plaintext bundle and was the one read path leaving no attribution.
            lambda: self._svc.get_secret(secret_id=secret_id, include_value=True, accessed_by=owner_id),
        )
        if existing is None:
            raise LookupError(f"Credential secret {secret_id!r} not found or expired")
        self._require_owner(existing, secret_id, owner_id)

        current_creds = json.loads(existing["value"])
        current_creds.update(new_credentials)
        if "token_url" in new_credentials:  # #22234: a PUT must not redirect refreshes to an attacker URL
            await require_public_https_url(current_creds["token_url"])

        auth_type_name = (existing.get("metadata") or {}).get("auth_type")
        if auth_type_name:
            from autobot_shared.auth import resolve_auth_type, validate_config_against_schema

            auth_cls = resolve_auth_type(auth_type_name)
            if auth_cls is not None:
                errors = validate_config_against_schema(auth_cls, current_creds)
                if errors:
                    raise ValueError("; ".join(errors))

        new_value = json.dumps(current_creds, ensure_ascii=False)
        updated = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.update_secret(secret_id=secret_id, value=new_value, updated_by=owner_id),
        )
        if not updated:  # revoked since the read above
            raise LookupError(f"Credential secret {secret_id!r} not found or expired")
        if _vault_write_enabled():
            await mirror_credential_to_vault(secret_id, owner_id, new_value)

    async def revoke(self, secret_id: str, owner_id: str) -> None:
        """Delete the secret. Called on connector delete.

        #13628: guarded like the read paths. This was the one mutating site with
        no ownership check at all — any caller holding a ``secret_id`` could
        delete another owner's credential. A missing secret is left to
        ``delete_secret`` so revoking an already-gone credential stays idempotent.
        """
        existing = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.get_secret(secret_id=secret_id, include_value=False),
        )
        if existing is not None:
            self._require_owner(existing, secret_id, owner_id)
        await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.delete_secret(
                secret_id=secret_id,
                deleted_by=owner_id,
            ),
        )
        if _vault_write_enabled():
            await delete_credential_from_vault(secret_id, owner_id)

    # ------------------------------------------------------------------
    # OAuth 2.0 authorization-code tokens (ADR-007 §7 / GH#9019)
    # ------------------------------------------------------------------

    async def store_oauth(
        self,
        connector_id: str,
        owner_id: str,
        provider: str,
        token_response: dict,
        token_url: str,
        scopes: list,
    ) -> str:
        """Persist a token set obtained via the OAuth auth-code flow.

        Stores the user's credential bundle (access + refresh token, provider,
        token endpoint).  The OAuth *application* credentials are operator-owned
        and are NOT copied in: :meth:`get_access_token` resolves them from
        provider config at refresh time (#13630).  Returns the secret id.
        """
        creds = self._oauth_bundle(token_response, token_url, scopes, provider)
        return await self._persist_oauth_bundle(
            connector_id, owner_id, creds, {"provider": provider, "connector_id": connector_id}
        )

    async def store_refreshable_oauth(self, connector_id: str, owner_id: str, config: dict) -> str:
        """Persist an ``OAuthRefreshAuth`` credential so it can refresh itself (#22234).

        Same bundle shape and write path as :meth:`store_oauth`, plus the app
        credentials :meth:`_resolve_app_credentials` falls back to. Raises
        ValueError for a missing/empty required field, at create time.
        """
        metadata = {"auth_type": "OAuthRefreshAuth", "connector_id": connector_id}
        bundle = self._refreshable_bundle(config)
        await require_public_https_url(bundle["token_url"])
        return await self._persist_oauth_bundle(connector_id, owner_id, bundle, metadata)

    async def store_bridged(self, connector_id: str, owner_id: str, auth_cls: type, config: dict) -> str:
        """Store a Secrets-page credential in the shape its auth type reads back (#22234)."""
        if auth_cls.__name__ == "OAuthRefreshAuth":
            return await self.store_refreshable_oauth(connector_id, owner_id, config)
        return (await self.store(connector_id, owner_id, auth_cls, config))[0]

    async def _persist_oauth_bundle(self, connector_id: str, owner_id: str, creds: dict, metadata: dict) -> str:
        """Write one OAuth bundle as a ``connector_oauth_token`` secret; return its id."""
        name = connector_secret_name(connector_id)
        value = json.dumps(creds, ensure_ascii=False)
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.create_secret(
                name=name,
                secret_type=SecretType.CONNECTOR_OAUTH_TOKEN.value,
                value=value,
                scope="user",
                created_by=owner_id,
                metadata=metadata,
            ),
        )
        if _vault_write_enabled():
            await mirror_credential_to_vault(
                result["id"],
                owner_id,
                value,
                name=name,
                secret_type=SecretType.CONNECTOR_OAUTH_TOKEN.value,
            )
        return result["id"]

    async def _read_oauth_creds(self, secret_id: str, owner_id: str) -> dict:
        """Read + authorize the OAuth bundle. Used for both the first read and the
        double-check inside the lease (#13627)."""
        secret = None
        if _vault_read_enabled():
            secret = await load_imported_credential(secret_id, owner_id)
        if secret is None:
            secret = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: self._svc.get_secret(secret_id=secret_id, include_value=True, accessed_by=owner_id),
            )
        if secret is None:
            raise LookupError(f"OAuth secret {secret_id!r} not found or expired")
        self._require_owner(secret, secret_id, owner_id)
        return json.loads(secret["value"])

    @staticmethod
    async def _refresh_lock_available(secret_id: str) -> bool:
        """Whether the refresh lease can be taken at all (#13627).

        Distinguishes "another worker holds the lease" from "there is no Redis to
        hold it in" — ``LeaderLease`` reports both as a failed acquisition.
        """
        try:
            from autobot_shared.redis_client import get_async_redis_client

            redis = await get_async_redis_client(database=_REFRESH_DB)
            if redis is None:
                return False
            # Ask whether the key is actually held. "A client object exists" is the
            # wrong question: LeaderLease swallows any Redis error and returns
            # False, so a degraded-but-pingable Redis (OOM, MISCONF, read-only
            # replica) would look like "someone else is refreshing" and make every
            # refresh wait then fail — the same total outage this guards against.
            return await redis.get(_refresh_lock_key(secret_id)) is not None
        except Exception:
            return False

    async def _await_refreshed_token(self, secret_id: str, owner_id: str) -> str:
        """Wait for the lease holder's refresh to land, then return its token (#13627).

        The loser of the race must not call the token endpoint — that is the whole
        point of serializing. Polls the stored credential until the holder's write
        appears, then fails loudly rather than falling through to an
        unsynchronized refresh, which would reintroduce the bug.
        """
        deadline = time.monotonic() + _refresh_wait_s()
        delay = _refresh_poll_s()
        while time.monotonic() < deadline:
            await asyncio.sleep(delay)
            # Back off: a waiter polling every 200ms drives a sqlite
            # connect/decrypt/UPDATE/commit per iteration through
            # ``_update_access_tracking``, inflating the access audit with
            # non-accesses and loading the shared executor.
            delay = min(delay * 2, 2.0)
            creds = await self._read_oauth_creds(secret_id, owner_id)
            token = creds.get("access_token")
            if token and not self._access_token_expired(creds.get("access_token_expires_at")):
                return token
            # Take over if the holder died or its refresh failed — otherwise one
            # provider error costs every waiter the full wait and then reports a
            # misleading "timed out waiting for a concurrent refresh".
            takeover = refresh_lease(secret_id)
            if await takeover.update_leadership():
                try:
                    return await self._refresh_and_store(secret_id, owner_id, creds)
                finally:
                    await _release_quietly(takeover)
        raise TimeoutError(
            f"Timed out after {_refresh_wait_s()}s waiting for a concurrent OAuth refresh of {secret_id!r}. "
            "Refusing to refresh unsynchronized — a second refresh can invalidate the rotated token."
        )

    async def get_access_token(self, secret_id: str, owner_id: str) -> str:
        """Return a valid access token, refreshing + rotating the secret in place.

        Raises PermissionError on owner mismatch, LookupError when the secret is
        missing or holds no refresh token while the access token is expired.
        Propagates RuntimeError from the token endpoint on a failed refresh.
        Raises TimeoutError (#13627) when another worker holds the refresh lease
        and does not publish a token within the wait window — the caller should
        treat that as retryable rather than fatal.

        When the vault-read flag is on, the vault envelope store is tried first
        (matching :meth:`load`'s expand-phase read-first behaviour, #10088 Task 5) —
        OAuth-managed connector tokens follow the same cutover path as static creds.
        """
        creds = await self._read_oauth_creds(secret_id, owner_id)
        access_token = creds.get("access_token")
        if access_token and not self._access_token_expired(creds.get("access_token_expires_at")):
            return access_token

        # #13627: serialize the refresh per credential. A scheduled sync overlapping
        # a user-triggered one is ordinary operation, and both would otherwise
        # refresh with the same token. Providers that rotate on each use (GitLab,
        # see below) then issue two successors, the second write wins, and the
        # stored token may not be the provider's valid one — the next refresh fails
        # permanently and the user must re-authorize. Some providers treat reuse of
        # a rotated token as a breach signal and revoke the whole grant family
        # (OAuth 2.0 Security BCP 4.14.2), turning the race into a full disconnect.
        lease = refresh_lease(secret_id)
        if not await lease.update_leadership():
            # LeaderLease returns False both when another holder has the lease and
            # when Redis is simply unavailable, and the two need opposite handling.
            # Treating "no Redis" as "someone else is refreshing" would make every
            # refresh wait and then fail — a total outage of connector auth wherever
            # Redis is not running, which is far worse than the race being fixed.
            if await self._refresh_lock_available(secret_id):
                # Someone else holds it. Wait for their write instead of issuing a
                # second refresh — the loser must not touch the token endpoint.
                return await self._await_refreshed_token(secret_id, owner_id)
            logger.warning(
                "OAuth refresh could not be serialized (no Redis) — proceeding unsynchronized. "
                "A concurrent refresh may invalidate a rotated refresh token (#13627)."
            )
            return await self._refresh_and_store(secret_id, owner_id, creds)

        try:
            # Double-checked read: the holder may have finished between our first
            # read and our acquiring the lease.
            recheck = await self._read_oauth_creds(secret_id, owner_id)
            token = recheck.get("access_token")
            if token and not self._access_token_expired(recheck.get("access_token_expires_at")):
                return token
            creds = recheck
            return await self._refresh_and_store(secret_id, owner_id, creds)
        finally:
            await _release_quietly(lease)

    async def _refresh_and_store(self, secret_id: str, owner_id: str, creds: dict) -> str:
        """Refresh at the provider and persist. Caller MUST hold the lease (#13627)."""
        refresh_token = creds.get("refresh_token")
        if not refresh_token:
            raise LookupError(
                f"OAuth secret {secret_id!r} access token expired and no refresh token — re-auth required"
            )

        from knowledge.connectors import oauth_flow

        token_url, client_id, client_secret = self._resolve_app_credentials(creds)
        provider = oauth_flow.find_provider(creds.get("provider"))
        token_response = await oauth_flow.refresh_access_token(
            token_url,
            client_id,
            client_secret,
            refresh_token,
            # #22234: every refresh is pinned to a public IP, whoever wrote the credential.
            connector=await pinned_token_connector(token_url, provider),
            provider=provider,
        )
        creds["access_token"] = token_response["access_token"]
        # #13626: ``expires_in`` is RECOMMENDED, not REQUIRED, on a refresh
        # response (RFC 6749 §5.1) and several providers omit it. Writing None
        # through here set the expiry to "never", and since a missing expiry is
        # treated as non-expiring the credential was never refreshed again — the
        # token lapsed server-side and every later sync failed with a 401, hours
        # or days after the refresh that caused it.
        #
        # Reuse the lifetime the provider last reported. Carrying the old
        # ``access_token_expires_at`` forward instead would not work: a refresh
        # only runs once that timestamp is already past, so the credential would
        # look expired immediately and re-refresh on every single call.
        # Parse first, then branch on the parsed value. Guarding on the raw one
        # let a malformed ``expires_in`` ("", "n/a", "3600s", []) pass the
        # "reported?" test while still deriving None — which cleared the expiry
        # (recreating this very bug) *and* overwrote the stored lifetime, so even
        # a later well-formed refresh had nothing to fall back to.
        reported_expires_in = self._lifetime_seconds(token_response.get("expires_in"))
        effective_expires_in = (
            reported_expires_in if reported_expires_in is not None else creds.get("access_token_lifetime_seconds")
        )
        if reported_expires_in is None and effective_expires_in is not None:
            # No interpolation from *creds*: every value read out of the
            # decrypted bundle is sensitive, including the provider name and the
            # lifetime, and this warning is not worth putting any of it in logs.
            # The actionable signal is simply that the fallback fired — the
            # original bug's whole character was leaving no trace at all.
            logger.warning(
                "OAuth refresh response omitted a usable expires_in — reusing the stored lifetime for this credential"
            )
        creds["access_token_expires_at"] = self._expiry_iso(effective_expires_in)
        if reported_expires_in is not None:
            creds["access_token_lifetime_seconds"] = reported_expires_in
        if token_response.get("refresh_token"):
            # Providers like GitLab rotate the refresh token on each use.
            creds["refresh_token"] = token_response["refresh_token"]

        value = json.dumps(creds, ensure_ascii=False)
        await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self._svc.update_secret(
                secret_id=secret_id,
                value=value,
                updated_by=owner_id,
            ),
        )
        if _vault_write_enabled():
            await mirror_credential_to_vault(secret_id, owner_id, value)
        return creds["access_token"]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _require_owner(secret: dict, secret_id: str, owner_id: str) -> None:
        """Refuse to release a credential that is not provably *owner_id*'s (#13628).

        A missing ``created_by`` is a **denial**, not a skip. The previous form
        was ``if stored_owner and stored_owner != owner_id``, so a secret with an
        empty owner was readable, rotatable and refreshable by *any* caller.

        Defence in depth rather than a known live hole: every writer in this repo
        goes through ``store()``, which always sets ``created_by``. The exposure
        is a row that reaches the table another way — a direct DB write, a NULL
        column, or a future writer that forgets. This guard is the only per-user
        boundary on a decrypted connector secret, so an unattributable credential
        must fail closed rather than open.
        """
        stored_owner = secret.get("created_by") or ""
        if not stored_owner:
            raise PermissionError(
                f"Credential secret {secret_id!r} has no recorded owner — refusing to release it. "
                "Re-create the credential so it carries an owner."
            )
        if stored_owner != owner_id:
            raise PermissionError(f"owner_id mismatch for secret {secret_id!r}: expected {stored_owner!r}")

    @staticmethod
    def _resolve_app_credentials(creds: dict) -> tuple[str, str, str]:
        """Return (token_url, client_id, client_secret) for a refresh (#13630).

        Resolved from operator provider config at use time, so a rotated app secret
        takes effect on the next refresh. Pre-#13630 bundles still carry a snapshot
        copy, used only when config yields nothing and logged at WARNING (no value).
        Raises ValueError when neither source has the credentials.
        """
        stored = (creds.get("token_url", ""), creds.get("client_id", ""), creds.get("client_secret", ""))
        provider = resolved = None
        if creds.get("provider"):
            from knowledge.connectors import oauth_flow

            try:
                provider = oauth_flow.get_provider(creds["provider"])
                resolved = oauth_flow.resolve_client_credentials(provider)
            except (KeyError, ValueError):
                pass  # unknown or unconfigured: try the legacy copy
        if resolved is not None:
            return (getattr(provider, "token_url", "") or stored[0], resolved[0], resolved[1])
        if not (stored[1] and stored[2]):
            raise ValueError("OAuth app credentials are not configured for this credential's provider")
        logger.warning(
            "OAuth refresh used the app credentials copied into a legacy credential bundle because "
            "provider config yields none; configure the provider's OAuth app (#13630)."
        )
        return stored

    @staticmethod
    def _access_token_expired(expires_at_iso: str | None) -> bool:
        """True when the access token is unusable within the refresh skew window.

        A missing expiry is treated as non-expiring (some providers omit it).
        """
        if not expires_at_iso:
            return False
        try:
            expires_at = parse_utc_iso(expires_at_iso)
        except (ValueError, TypeError):
            return True
        return now_utc() + timedelta(seconds=ACCESS_TOKEN_REFRESH_SKEW_SECONDS) >= expires_at

    @staticmethod
    def _sensitive_fields(auth_cls: type) -> frozenset:
        fields = getattr(auth_cls, "__sensitive_fields__", None)
        if fields is None:
            raise ValueError(f"{auth_cls.__name__} has no __sensitive_fields__ — cannot separate credentials")
        return fields


# ---------------------------------------------------------------------------
# Module-level singleton factory (ADR-007, GH#9099)
# ---------------------------------------------------------------------------


def _build_credential_store() -> "ConnectorCredentialStore":
    from services.secrets_service import get_secrets_service

    return ConnectorCredentialStore(get_secrets_service())


get_credential_store = lazy_singleton(_build_credential_store)


def reset_credential_store() -> None:
    """Reset the singleton (test isolation / key rotation).

    Creates a fresh lazy_singleton closure so the next get_credential_store()
    call rebuilds with the current SecretsService instance.
    """
    global get_credential_store
    get_credential_store = lazy_singleton(_build_credential_store)
