# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""HTTP client for the autobot-backend envelope-secrets System vault (#10153, #10492).

Legacy READ client since #22630. The SLM's own vault is ``services.slm_vault``; every SLM secret is
written there and nowhere else, and the main backend never holds one. This client remains only so a
value an earlier version left in the backend's System vault stays readable until it is migrated through
a human-approved proposal (``services.slm_secret_migration``), and for the backend-bound calls that
still name it (``sso_rotation.rotate_kek``). Its credentials below are bootstrap keys: they are read
from the environment once at import, are not secrets any vault can hold (the vault they would unlock is
the one they authenticate to), and are not rotated through a vault. Rotating one means changing the
environment and restarting the SLM, as for every other bootstrap key.

The SLM Manager is a *client* of the envelope-secrets API.  Auth priority:

1. ``AUTOBOT_INTERNAL_API_KEY`` (Option A — #10492): the shared internal-API key
   that the SLM already uses for voice/personality proxying.  Sent as
   ``X-Internal-API-Key`` header; the backend maps it to synthetic service_id
   ``"slm-backend"``.  This is the default and requires no extra provisioning.
2. HMAC ``X-Service-*`` (legacy / per-service key): used when ``SLM_SERVICE_KEY``
   is set but ``AUTOBOT_INTERNAL_API_KEY`` is absent.  Present for
   forward-compatibility with future per-service key deployments.

``is_configured()`` returns True when *either* credential is available, so the
vault path activates on any standard deployment that sets
``AUTOBOT_INTERNAL_API_KEY`` (no ``SLM_SERVICE_KEY`` provisioning needed).

Configuration (read from env at module import):
    AUTOBOT_INTERNAL_API_KEY — shared internal API key (primary; set on both services).
    SLM_SERVICE_ID      — service identifier for HMAC path (default: "slm-backend").
    SLM_SERVICE_KEY     — 256-bit hex-encoded HMAC secret (HMAC path fallback).
    SLM_AUTHORITY_BASE_URL — base URL of autobot-backend (e.g. http://127.0.0.1:8001).

Never log the service key or any secret value.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from typing import Any

import aiohttp

from autobot_shared import node_proxy
from autobot_shared.env_utils import env_float
from autobot_shared.http_client import get_http_client, sign_request
from config import _get_ssot_backend_url
from vault_copy_id import parse_copy_id

logger = logging.getLogger(__name__)


def copy_id_or_none(raw: object, *, label: str) -> uuid.UUID | None:
    """The backend copy id a stored vault reference names, or None; a malformed one warns with *label* only."""
    return parse_copy_id(raw, label=label, warn=logger.warning)


# ---------------------------------------------------------------------------
# Module-level configuration — read once from env, never hard-coded.
# ---------------------------------------------------------------------------
_SERVICE_ID: str = os.getenv("SLM_SERVICE_ID", "slm-backend")
_SERVICE_KEY: str = os.getenv(
    "SLM_SERVICE_KEY", ""
)  # HMAC fallback; a bootstrap key (see module docstring), never vaulted
_BACKEND_BASE_URL: str = os.getenv("SLM_AUTHORITY_BASE_URL", _get_ssot_backend_url()).rstrip("/")
_SYSTEM_VAULT_PATH = "/api/v2/secrets/system"
_REQUEST_TIMEOUT_SECONDS: float = env_float("SLM_VAULT_CLIENT_TIMEOUT", 10)


class VaultClientError(Exception):
    """Raised when the vault API call fails (HTTP error, config missing, …)."""


class VaultSecretNotFound(VaultClientError):
    """404 from the vault API — secret does not exist."""


def is_configured() -> bool:
    """Return True when either auth credential is available.

    Option A (#10492): ``AUTOBOT_INTERNAL_API_KEY`` (primary, no extra provisioning).
    HMAC fallback: ``SLM_SERVICE_KEY`` (per-service key stored in Redis).
    Callers use this to gate the vault path vs the legacy local store.
    """
    return bool(node_proxy.key_headers() or _SERVICE_KEY)


def _check_configured() -> None:
    """Raise early with a clear message when no auth credential is configured."""
    if not is_configured():
        raise VaultClientError(
            "No vault auth credential configured; set AUTOBOT_INTERNAL_API_KEY (shared internal key) "
            "or SLM_SERVICE_KEY (hex-encoded 256-bit HMAC key) in slm-secrets.env."
        )


def _auth_headers(method: str, path: str) -> dict[str, str]:
    """Build auth headers for a single request.

    Preference order: X-Internal-API-Key (Option A, #10492) when available; fall
    back to HMAC X-Service-* headers when only SLM_SERVICE_KEY is set.
    """
    key_headers = node_proxy.key_headers()  # one source, read per call; {} when unset, never an empty header
    if key_headers:
        return key_headers
    if not _SERVICE_KEY:  # fail closed: never sign with an empty key
        raise VaultClientError("No vault auth credential configured (AUTOBOT_INTERNAL_API_KEY or SLM_SERVICE_KEY).")
    return sign_request(_SERVICE_ID, _SERVICE_KEY, method, path, int(time.time()))


async def _request(method: str, path: str, **kwargs: Any) -> Any:
    """Issue one authenticated HTTP request; map status codes to exceptions.

    Routed through the shared pooled client (#13134) so vault calls share the
    same connection pool / resource-exhaustion guard as the rest of the SLM
    backend, instead of opening a new TCP connection per call. Auth headers
    (X-Internal-API-Key / HMAC X-Service-*) are unchanged — forwarded as a
    per-request kwarg exactly as before.
    """
    _check_configured()
    url = f"{_BACKEND_BASE_URL}{path}"
    headers = _auth_headers(method, path)
    timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS)
    async with get_http_client().tracked_request(method, url, headers=headers, timeout=timeout, **kwargs) as resp:
        if resp.status == 404:
            raise VaultSecretNotFound(f"secret not found at {path}")
        if resp.status == 401 and "X-Internal-API-Key" in headers:  # #20750: a key mismatch, made visible
            from services.backend_key_finding import report_backend_refused_internal_key

            await report_backend_refused_internal_key(path)
        if resp.status == 204:
            return None
        if not resp.ok:
            body = await resp.text()
            logger.warning("Vault API request failed: %s answered HTTP %s", method, resp.status)  # never the body
            raise VaultClientError(f"vault API {method} {path} returned {resp.status}: {body[:200]}")
        return await resp.json()


async def vault_create(name: str, secret_type: str, value: str) -> dict[str, Any]:
    """Create a secret in the system vault; returns the metadata dict."""
    payload = {"owner_vault": "system", "name": name, "secret_type": secret_type, "value": value}
    # Log only the (non-sensitive) type label — CodeQL taints `name` because this
    # function also receives the secret `value`; the name is an identifier, not a value.
    logger.info("vault-client: creating system secret type=%s", secret_type)
    return await _request("POST", _SYSTEM_VAULT_PATH, json=payload)


async def vault_read(secret_id: uuid.UUID) -> str:
    """Read and return the plaintext value of a system-vault secret."""
    path = f"{_SYSTEM_VAULT_PATH}/{secret_id}"
    data = await _request("GET", path)
    if not isinstance(data, dict) or "value" not in data:
        raise VaultClientError(f"vault read for {secret_id} returned no 'value' field")
    return data["value"]


async def vault_rotate(secret_id: uuid.UUID, new_value: str) -> dict[str, Any]:
    """Re-seal a system-vault secret with a new plaintext value (rotate_value)."""
    path = f"{_SYSTEM_VAULT_PATH}/{secret_id}"
    logger.info("vault-client: rotating system secret id=%s", secret_id)
    return await _request("PUT", path, json={"value": new_value})


async def vault_delete(secret_id: uuid.UUID) -> None:
    """Delete a system-vault secret."""
    path = f"{_SYSTEM_VAULT_PATH}/{secret_id}"
    logger.info("vault-client: deleting system secret id=%s", secret_id)
    await _request("DELETE", path)


async def delete_backend_copy(secret_id: uuid.UUID) -> bool:
    """Remove an earlier main-backend copy because an admin asked to delete the secret.

    The ONE rule for every admin-requested delete (SSO provider, LLM key, system secret): every copy goes,
    so a deleted secret cannot resurrect through the fallback read (#10337). Already gone (404) counts as
    removed and returns ``True``. Any other failure is logged by exception type only and RAISES
    ``VaultClientError``: the caller keeps its references and the admin retries, so a copy that is still
    readable is never reported as deleted. Never logs a value.
    """
    try:
        await vault_delete(secret_id)
    except VaultSecretNotFound:
        return True
    except VaultClientError as exc:
        logger.warning("vault-client: deleting the earlier main-backend copy failed: %s", type(exc).__name__)
        raise
    return True


async def vault_list() -> list[dict[str, Any]]:
    """List system-vault secret metadata accessible to this service identity."""
    return await _request("GET", _SYSTEM_VAULT_PATH)


async def vault_rewrap_kek(secret_id: uuid.UUID, new_root_key_b64: str) -> dict[str, Any]:
    """Rewrap DEKs under a new root key (KEK rotation, plaintext unchanged).

    ``new_root_key_b64`` must be URL-safe base64 encoding of 32 bytes — the
    same format the ``/api/v2/secrets/system/{id}/rewrap`` endpoint expects.

    Uses the **service-auth** system-vault rewrap route (not the user-auth
    ``/{id}/rewrap``) so the SLM service identity can perform KEK rotation.
    """
    path = f"{_SYSTEM_VAULT_PATH}/{secret_id}/rewrap"
    logger.info("vault-client: rewrapping KEK for secret id=%s", secret_id)
    return await _request("POST", path, json={"new_root_key": new_root_key_b64})
