# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# backend/api/secrets.py
"""
Secrets Management API

Provides comprehensive secrets management with dual scope:
- Chat-scoped secrets: Only accessible within originating conversation
- General-scoped secrets: Accessible across all chats
- Multiple secret types: SSH keys, passwords, API keys
- Transfer capability: Move chat secrets to general pool
- Cleanup management: Handle secrets on chat deletion
"""

import asyncio
import base64
import json
import os
import re
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from api.infrastructure_host_rules import refuse_incomplete_host
from api.schemas_common import DataResponse
from api.schemas_system import (
    ChatSecretScope,
    ChatSecretsDeleteData,
    SecretCreatedData,
    SecretCreateRequest,
    SecretModel,
    SecretsListData,
    SecretsStatsData,
    SecretsStatusResponse,
    SecretTransferData,
    SecretTransferRequest,
    SecretTypesData,
    SecretUpdateRequest,
)
from api.secrets_audit import audit_secret_op, remember_actor, secret_name_of
from api.secrets_delete_outcome import checked_secret_name, error_for, record_delete_failure
from api.secrets_ownership import stamp_owner
from api.secrets_system_vault import create_system_vault_secret as _create_system_vault_secret
from api.secrets_system_vault import (
    delete_system_vault_secret,
    list_system_vault_secrets,
    rotate_system_vault_secret,
)
from api.secrets_update_audit import attempted_secret_name, update_outcome_for
from auth_middleware import check_admin_permission, get_auth_middleware
from autobot_memory_graph import AutoBotMemoryGraph
from autobot_shared.auth import resolve_auth_type, validate_config_against_schema
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import REFUSAL_TEXT
from autobot_shared.logging_manager import get_logger
from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.status_enums import SecretType
from autobot_shared.time_utils import parse_utc_iso
from knowledge.connectors.credential_store import ConnectorCredentialStore, get_credential_store
from security.secrets_store_reader import load_secrets_json, secret_log_ref
from services.audit.audit import AuditAction, audit_record  # GH#8290 Phase 2
from services.json_secrets_read import load_imported_json_secret
from services.provider_key_vault import mirror_provider_key_best_effort
from services.secret_names import ReservedSecretNameError, refuse_reserved_secret_name
from services.secrets_service import get_secrets_service
from type_defs.common import Metadata
from utils.secrets_store_migration import (
    ALL_SECRETS_STORE_FILES,
    ensure_and_read_shared_key,
    migrate_legacy_secrets_store,
)

logger = get_logger(__name__)

router = APIRouter()

# Security constants
SECRET_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_\-\.]+$")
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_MAX_REQUESTS = 30  # max requests per window

# Shared sliding-window limiter scoped to the secrets API (Issue #12646).
# Delegates to autobot_shared.rate_limiter.RateLimiter's custom single-window
# mode (window=60s, max=30) rather than the retired local in-memory class.
rate_limiter = RateLimiter(scope_prefix="secrets")


def validate_secret_name(name: str) -> str:
    """Validate and sanitize secret name"""
    if not SECRET_NAME_PATTERN.match(name):
        raise ValueError("Secret name must contain only alphanumeric characters, " "underscores, hyphens, and dots")
    return name


class SecretsManager:
    """Manages encrypted secrets with dual scope support"""

    def __init__(self):
        """Initialize secrets manager. Never touches disk (#14081 review
        round 4).

        The module-level ``secrets_manager`` singleton below runs this
        constructor at Python import time -- unavoidable without #14116's
        larger lazy-singleton conversion, which is out of scope here -- so
        any disk-touching failure here (a read-only canonical data
        directory, the legacy-store migration's own
        ``AmbiguousSecretsStoreError``) would previously crash every
        process that merely imported this module, before FastAPI's startup
        ordering exists to report it or an operator can act on it. That is
        exactly what broke ``hardened-smoke-test`` on #14110: the hardened
        compose overlay's read-only root made the canonical data directory
        unwritable, and ``_initialize_encryption()`` running here raised
        ``OSError`` straight out of the import of ``api.secrets``.

        Real initialization (data dir, one-time legacy->canonical
        migration, encryption key) is deferred to ``ensure_initialized()``,
        called explicitly once at FastAPI startup
        (``initialization/lifespan.py``) and, as a fallback for callers
        outside the app lifecycle (tests, scripts), lazily by the first
        method that actually touches the store.
        """
        self._init_lock = threading.RLock()
        self._initialized = False
        self.secrets_file: str | None = None
        self.key_file: str | None = None
        self.cipher: Fernet | None = None

        # Cache layer to reduce file I/O (Issue #327)
        self._secrets_cache: Dict[str, Dict] | None = None
        self._cache_lock = threading.RLock()  # Thread-safe access to cache
        self._cache_mtime: float | None = None  # Track file modification time

    def ensure_initialized(self) -> None:
        """Resolve the canonical data directory, migrate the legacy store,
        and load/generate the encryption key (#14081 review round 4).

        Safe to call more than once, from more than one thread -- a no-op
        after the first successful call.

        Raises:
            AmbiguousSecretsStoreError: both the legacy and canonical
                secrets-manager storage locations hold data; a human must
                resolve which is authoritative (see
                utils.secrets_store_migration).
            OSError: the canonical data directory could not be created or
                written to (e.g. a read-only filesystem).
        """
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            # Canonical data directory (#14081): resolve through ssot_config
            # directly rather than the legacy utils.paths_manager, which reads
            # an unset config.yaml "paths" key and silently falls back to a
            # CWD-relative "data/" -- landing the live secrets store outside
            # the subtree the filesystem MCP bridge excludes in production.
            data_dir = ssot_config.path.data_path
            data_dir.mkdir(parents=True, exist_ok=True)

            # Get paths using centralized configuration
            self.secrets_file = str(data_dir / "secrets.json")
            self.key_file = str(data_dir / "secrets.key")

            # One-time migration off the legacy CWD-relative resolver (#14081
            # review, #14113): must run before _initialize_encryption() decides
            # whether to load an existing key or mint a fresh one, or an
            # existing deployment's real store is silently orphaned. Migrates
            # the FULL secrets-store file set, not just this class's own
            # key+json (#14081 review round 5, finding 2) -- a process that
            # only ever constructs SecretsService (a celery worker) must
            # still get the shared key moved, or it silently mints its own.
            migrate_legacy_secrets_store(data_dir, ALL_SECRETS_STORE_FILES, "secrets store")

            self._initialize_encryption()
            self._initialized = True

    def _initialize_encryption(self):
        """Initialize or load encryption key.

        Delegates to ``ensure_and_read_shared_key`` (#14081 review round 5)
        rather than reading/generating ``self.key_file`` independently: it
        is the one code path -- shared with ``SecretsService`` -- that may
        create this file, cross-process-locked so two processes reaching a
        genuine first boot at once cannot each mint their own key.
        """
        self.cipher = Fernet(ensure_and_read_shared_key(Path(self.key_file).parent))

    def _encrypt_value(self, value: str) -> str:
        """Encrypt a secret value"""
        return base64.b64encode(self.cipher.encrypt(value.encode())).decode()

    def _decrypt_value(self, encrypted_value: str) -> str:
        """Decrypt a secret value"""
        return self.cipher.decrypt(base64.b64decode(encrypted_value.encode())).decode()

    def _load_secrets(self) -> Dict[str, Dict]:
        """
        Load secrets from encrypted storage with thread-safe caching (Issue #327).

        Uses in-memory cache to avoid repeated file reads with automatic
        invalidation if file is modified externally.

        Returns:
            Deep copy of secrets dict to prevent race conditions
        """
        self.ensure_initialized()
        with self._cache_lock:
            # Check if file exists
            if not os.path.exists(self.secrets_file):
                self._secrets_cache = {}
                self._cache_mtime = None
                return deepcopy(self._secrets_cache)

            # Get current file modification time
            try:
                current_mtime = os.path.getmtime(self.secrets_file)
            except OSError as e:
                logger.error("Failed to get secrets file mtime: %s", type(e).__name__)
                # File may have been deleted - return empty dict
                self._secrets_cache = {}
                self._cache_mtime = None
                return deepcopy(self._secrets_cache)

            # Check if cache is valid
            if self._secrets_cache is not None and self._cache_mtime == current_mtime:
                # Return deep copy to prevent race conditions
                return deepcopy(self._secrets_cache)

            # Cache miss or reload. #14126: absence and corruption differ — see secrets_store_reader.
            loaded = load_secrets_json(self.secrets_file)
            self._secrets_cache = {} if loaded is None else loaded
            self._cache_mtime = None if loaded is None else current_mtime
            return deepcopy(self._secrets_cache)

    def _save_secrets(self, secrets: Dict[str, Dict]):
        """
        Save secrets to encrypted storage with thread-safe cache update (Issue #327).

        Writes to disk immediately and updates in-memory cache with current mtime.
        Thread-safe to prevent race conditions during concurrent writes.

        Args:
            secrets: Secrets dictionary to save
        """

        def json_serializer(obj):
            """Serialize datetime and other objects to JSON-compatible strings."""
            if hasattr(obj, "isoformat"):
                return obj.isoformat()
            return str(obj)

        self.ensure_initialized()
        with self._cache_lock:
            with open(self.secrets_file, "w", encoding="utf-8") as f:
                # Values in `secrets` are Fernet-encrypted (stored as
                # `encrypted_value`); raw plaintext is never written to disk.
                # Fernet-encrypted `encrypted_value` fields — no plaintext secret is written.
                json.dump(secrets, f, indent=2, default=json_serializer)
            os.chmod(self.secrets_file, 0o600)  # Restrict permissions

            # Update cache and mtime after successful write
            self._secrets_cache = deepcopy(secrets)
            try:
                self._cache_mtime = os.path.getmtime(self.secrets_file)
            except OSError as e:
                logger.error("Failed to update cache mtime: %s", type(e).__name__)
                self._cache_mtime = None

    def _invalidate_cache(self):
        """
        Invalidate the secrets cache to force reload from disk (Issue #327).

        Thread-safe method to manually invalidate cache.
        Use when you know external processes have modified the secrets file.
        Note: Automatic mtime-based invalidation handles most cases.
        """
        with self._cache_lock:
            self._secrets_cache = None
            self._cache_mtime = None

    def create_secret(self, request: SecretCreateRequest) -> SecretModel:
        """Create a new secret (Issue #372 - uses model methods)."""
        refuse_reserved_secret_name(request.name)  # #17850: at the store, so no caller can skip it
        refuse_incomplete_host(request.type, request.metadata)  # #22145 E7
        secrets = self._load_secrets()
        if request.requires_chat_id():  # scope/chat_id consistency (Issue #372)
            raise ValueError("Chat-scoped secrets must have a chat_id")

        # Create secret model using model method (Issue #372)
        secret = request.to_secret_model()

        # Encrypt and store the secret value
        encrypted_value = self._encrypt_value(request.value)
        # #19476: JSON-native (ISO datetimes, plain enum values) so the cache
        # holds exactly what the file holds and a fresh process would load.
        secret_data = secret.model_dump(mode="json")
        secret_data["encrypted_value"] = encrypted_value

        secrets[secret.id] = secret_data
        self._save_secrets(secrets)

        logger.info("Created %s (ref: %s)", request.get_log_summary(), secret_log_ref(secret.id))
        return secret

    def get_secret(self, secret_id: str, chat_id: str | None = None) -> Dict | None:
        """Get a secret with access control"""
        secrets = self._load_secrets()
        secret_data = secrets.get(secret_id)

        if not secret_data:
            return None

        # Check access permissions
        if secret_data["scope"] == ChatSecretScope.CHAT:
            if not chat_id or secret_data["chat_id"] != chat_id:
                raise PermissionError("Access denied: Chat-scoped secret from different chat")

        # Return secret with decrypted value
        secret_data = secret_data.copy()
        secret_data["value"] = self._decrypt_value(secret_data["encrypted_value"])
        del secret_data["encrypted_value"]

        return secret_data

    def list_secrets(self, chat_id: str | None = None, scope: ChatSecretScope | None = None) -> List[Dict]:
        """List secrets with access control"""
        secrets = self._load_secrets()
        result = []

        for secret_id, secret_data in secrets.items():
            # Apply scope filter
            if scope and secret_data["scope"] != scope:
                continue

            # Apply access control
            if secret_data["scope"] == ChatSecretScope.CHAT:
                if not chat_id or secret_data["chat_id"] != chat_id:
                    continue

            # Return metadata without encrypted value
            safe_data = secret_data.copy()
            del safe_data["encrypted_value"]
            safe_data["has_value"] = True
            result.append(safe_data)

        return result

    def update_secret(
        self,
        secret_id: str,
        request: SecretUpdateRequest,
        chat_id: str | None = None,
    ) -> SecretModel | None:
        """Update a secret with access control"""
        secrets = self._load_secrets()
        secret_data = secrets.get(secret_id)

        if not secret_data:
            return None

        # Check access permissions
        if secret_data["scope"] == ChatSecretScope.CHAT:
            if not chat_id or secret_data["chat_id"] != chat_id:
                raise PermissionError("Access denied: Cannot modify chat-scoped secret from " "different chat")

        # Update fields
        if request.name is not None:
            secret_data["name"] = checked_secret_name(request.name)
        if request.description is not None:
            secret_data["description"] = request.description
        if request.tags is not None:
            secret_data["tags"] = request.tags
        if request.expires_at is not None:
            secret_data["expires_at"] = request.expires_at.isoformat() if request.expires_at else None
        if request.metadata is not None:
            secret_data["metadata"] = request.metadata
        if request.value is not None:  # #20557: applied through the store's own cipher, never dropped
            secret_data["encrypted_value"] = self._encrypt_value(request.value)

        secret_data["updated_at"] = datetime.now(tz=timezone.utc).isoformat()

        secrets[secret_id] = secret_data
        self._save_secrets(secrets)

        logger.info("Updated secret (ref: %s)", secret_log_ref(secret_id))

        # Return updated secret model
        safe_data = secret_data.copy()
        del safe_data["encrypted_value"]
        return SecretModel(**safe_data)

    def delete_secret(self, secret_id: str, chat_id: str | None = None) -> bool:
        """Delete a secret with access control"""
        secrets = self._load_secrets()
        secret_data = secrets.get(secret_id)

        if not secret_data:
            return False

        # Check access permissions
        if secret_data["scope"] == ChatSecretScope.CHAT:
            if not chat_id or secret_data["chat_id"] != chat_id:
                raise PermissionError("Access denied: Cannot delete chat-scoped secret from " "different chat")

        del secrets[secret_id]
        self._save_secrets(secrets)

        logger.info("Deleted secret (ref: %s)", secret_log_ref(secret_id))
        return True

    def transfer_secrets(self, request: SecretTransferRequest, chat_id: str | None = None) -> Metadata:
        """Transfer secrets between scopes"""
        secrets = self._load_secrets()
        transferred = []
        failed = []

        for secret_id in request.secret_ids:
            secret_data = secrets.get(secret_id)
            if not secret_data:
                failed.append({"secret_id": secret_id, "reason": REFUSAL_TEXT[404]})
                continue

            # Check access permissions for source
            if secret_data["scope"] == ChatSecretScope.CHAT:
                if not chat_id or secret_data["chat_id"] != chat_id:
                    failed.append({"secret_id": secret_id, "reason": "Access denied"})
                    continue

            # Validate target scope
            if request.target_scope == ChatSecretScope.CHAT and not request.target_chat_id:
                failed.append(
                    {
                        "secret_id": secret_id,
                        "reason": "Target chat_id required for chat scope",
                    }
                )
                continue

            # Perform transfer
            secret_data["scope"] = request.target_scope
            if request.target_scope == ChatSecretScope.CHAT:
                secret_data["chat_id"] = request.target_chat_id
            else:
                secret_data["chat_id"] = None

            secret_data["updated_at"] = datetime.now(tz=timezone.utc).isoformat()
            secret_data["metadata"]["transfer_history"] = secret_data["metadata"].get("transfer_history", [])
            secret_data["metadata"]["transfer_history"].append(
                {
                    "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                    "from_scope": secret_data.get("original_scope", "unknown"),
                    "to_scope": request.target_scope,
                    "from_chat_id": chat_id,
                    "to_chat_id": request.target_chat_id,
                }
            )

            secrets[secret_id] = secret_data
            transferred.append(secret_id)

        self._save_secrets(secrets)

        logger.info("Transferred %s secrets, %s failed", len(transferred), len(failed))
        return {
            "transferred": transferred,
            "failed": failed,
            "total_requested": len(request.secret_ids),
        }

    def cleanup_chat_secrets(self, chat_id: str) -> Metadata:
        """Clean up secrets when a chat is deleted"""
        secrets = self._load_secrets()
        chat_secrets = []

        # Find all secrets for this chat
        for secret_id, secret_data in secrets.items():
            if secret_data["scope"] == ChatSecretScope.CHAT and secret_data["chat_id"] == chat_id:
                chat_secrets.append(
                    {
                        "id": secret_id,
                        "name": secret_data["name"],
                        "type": secret_data["type"],
                        "description": secret_data["description"],
                    }
                )

        return {
            "chat_id": chat_id,
            "secrets_found": chat_secrets,
            "total_count": len(chat_secrets),
        }

    def delete_chat_secrets(self, chat_id: str, secret_ids: List[str] | None = None) -> Metadata:
        """Delete specific or all secrets for a chat"""
        secrets = self._load_secrets()
        deleted = []

        for secret_id, secret_data in list(secrets.items()):
            if secret_data["scope"] == ChatSecretScope.CHAT and secret_data["chat_id"] == chat_id:
                if secret_ids is None or secret_id in secret_ids:
                    del secrets[secret_id]
                    deleted.append({"id": secret_id, "name": secret_data["name"]})

        self._save_secrets(secrets)

        logger.info("Deleted %s secrets for chat %s", len(deleted), chat_id)
        return {
            "chat_id": chat_id,
            "deleted_secrets": deleted,
            "total_deleted": len(deleted),
        }


# Global secrets manager instance
secrets_manager = SecretsManager()


def get_client_id(request: Request) -> str:
    """Extract client identifier for rate limiting.

    Only trusts X-Forwarded-For when the direct TCP peer is a known
    reverse proxy (Issue #2252).  Delegates to get_client_ip().
    """
    return get_client_ip(request) or "unknown"


async def check_rate_limit(request: Request) -> None:
    """Check rate limit and raise exception if exceeded"""
    client_id = get_client_id(request)
    allowed = await rate_limiter.acquire_window(
        client_id, max_requests=RATE_LIMIT_MAX_REQUESTS, window_seconds=RATE_LIMIT_WINDOW
    )
    if not allowed:
        logger.warning("[Secrets] Rate limit exceeded for client: %s", client_id)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please try again later.",
            headers={"Retry-After": str(RATE_LIMIT_WINDOW)},
        )


async def _mirror_llm_provider_key(name: str, value: str, user: Dict | None) -> None:
    """Best-effort System-vault mirror for an LLM-provider-key capture (#10088 Task 7).

    No-op for any secret name that isn't a known LLM provider key (see
    ``provider_key_vault.LLM_PROVIDER_KEY_NAMES``). Never raises -- a
    dev/test environment without a configured vault root key must not turn a
    successful legacy secret creation into a failed request.
    """
    raw_user_id = (user or {}).get("user_id")
    try:
        created_by = uuid.UUID(str(raw_user_id))
    except (TypeError, ValueError):
        created_by = uuid.UUID("00000000-0000-0000-0000-000000000000")
    await mirror_provider_key_best_effort(name, value, created_by)


async def _get_connector_bridged_secret(secret_id: str, owner_id: str) -> Dict | None:
    """Metadata for a connector-bridged secret, never its raw credential (#16428).

    Returns ``None`` on not-found so the caller can fall through, same
    contract as the other two stores this dual-read already tries. Carries
    no ``value`` key at all -- like ``SecretModel`` (the legacy CREATE/PUT
    response shape), which has no such field either; a caller wanting a
    guaranteed-present ``value`` key (``_get_secret_dual_read``, GET's own
    contract) adds it itself.
    """
    secret = await asyncio.get_running_loop().run_in_executor(
        None,
        lambda: get_secrets_service().get_secret(secret_id=secret_id, include_value=False, accessed_by=owner_id),
    )
    if secret is None:
        return None
    ConnectorCredentialStore._require_owner(secret, secret_id, owner_id)
    # #16428: normalise to the same "type" key create_secret's connector-bridge response
    # and the legacy path both use -- SecretsService's own row shape names it "secret_type".
    secret = dict(secret)
    secret["type"] = secret.pop("secret_type", None)
    return secret


async def _get_secret_dual_read(secret_id: str, chat_id: str | None, owner_id: str = "unknown") -> Dict | None:
    """Try the unified envelope store (#10088 Task 3), the legacy JSON file, then
    ConnectorCredentialStore's backing service (#16428) -- in that order.

    Chat-scope access control is enforced identically on the first two paths so
    a secret imported into the unified store is never *less* protected than it
    was in the legacy file. A connector-bridged secret carries no chat scope.
    """
    secret = await load_imported_json_secret(secret_id)
    if secret is not None:
        if secret.get("scope") == ChatSecretScope.CHAT.value:
            if not chat_id or secret.get("chat_id") != chat_id:
                raise PermissionError("Access denied: Chat-scoped secret from different chat")
        return secret
    # Issue #666: Wrap blocking file I/O in asyncio.to_thread
    secret = await asyncio.to_thread(secrets_manager.get_secret, secret_id, chat_id=chat_id)
    if secret is not None:
        return secret
    bridged = await _get_connector_bridged_secret(secret_id, owner_id)
    if bridged is None:
        return None
    # GET's own contract: every result carries a "value" key, real for a
    # legacy secret (above) or None for a bridged one -- never absent.
    return {**bridged, "value": None}


# API Endpoints


def _connector_secret_metadata(secret_id: str, request: SecretCreateRequest) -> Dict:
    """Metadata-only response for a connector-bridged secret (#16428).

    Shaped like ``SecretModel.dict()`` (the legacy path's response), minus
    ``value`` -- a bridged secret's raw credential is never returned, by the
    owner's decision on #16428/#13632.
    """
    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": secret_id,
        "name": request.name,
        "type": request.type.value,
        "scope": request.scope.value,
        "chat_id": request.chat_id,
        "description": request.description or "",
        "tags": request.tags,
        "created_at": now,
        "updated_at": now,
        "expires_at": request.expires_at.isoformat() if request.expires_at else None,
        "metadata": {**request.metadata, "connector_id": request.connector_id, "auth_type": request.auth_type},
    }


async def _create_connector_bridged_secret(request: SecretCreateRequest, owner_id: str) -> Dict:
    """Validate and store a connector-bridged secret through ConnectorCredentialStore.

    Raises ValueError (-> 400) for an unknown auth_type or a credentials dict
    missing a field auth_type's schema requires.
    """
    auth_cls = resolve_auth_type(request.auth_type)
    if auth_cls is None:
        raise ValueError(f"unknown auth_type: {request.auth_type!r}")
    errors = validate_config_against_schema(auth_cls, request.credentials)
    if errors:
        raise ValueError("; ".join(errors))

    secret_id = await get_credential_store().store_bridged(
        request.connector_id, owner_id, auth_cls, request.credentials
    )
    return _connector_secret_metadata(secret_id, request)


@router.post("/", response_model=DataResponse[SecretCreatedData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_secret",
    error_code_prefix="SECRETS",
)
async def create_secret(
    request: SecretCreateRequest,
    http_request: Request,
    admin_check: bool = Depends(check_admin_permission),
):
    """Create a new secret (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    try:
        refuse_reserved_secret_name(request.name)  # #17850: one fixed 409 on every create branch, audited below
        _user = get_auth_middleware().get_user_from_request(http_request)
        if request.connector_id is not None:
            # #16428: bridged to ConnectorCredentialStore, never to this
            # store's own file -- #13632's one-store decision.
            owner_id = str((_user or {}).get("user_id", "unknown"))
            secret_data = await _create_connector_bridged_secret(request, owner_id)
            secret_id = secret_data["id"]
        elif request.visibility == "system":
            # #17099: routed to the vault services actually read, not this
            # store's own file -- see _create_system_vault_secret.
            owner_id = str((_user or {}).get("user_id", "unknown"))
            secret_data = await _create_system_vault_secret(request, owner_id)
            secret_id = secret_data["id"]
        else:
            # Issue #666: Wrap blocking file I/O in asyncio.to_thread
            # #19476: owner/org come from the authenticated principal.
            secret = await asyncio.to_thread(secrets_manager.create_secret, stamp_owner(request, _user))
            secret_data = secret.model_dump(mode="json")
            secret_id = secret.id
            # #10088 Task 7: mirror LLM-provider-key captures into the System vault
            # (best-effort -- never turns a successful legacy write into a failure).
            await _mirror_llm_provider_key(request.name, request.value, _user)

        await audit_secret_op("CREATE", secret_id, http_request, name=request.name)
        audit_record(
            user_id=str((_user or {}).get("user_id", "unknown")),
            action=AuditAction.API_KEY_CREATE,
            resource_type="secret",
            resource_id=secret_id,
            ip_address=http_request.client.host if http_request.client else "unknown",
            session_id=None,
            outcome="success",
        )
        return JSONResponse(
            status_code=200 if secret_data.get("already_existed") else 201,
            content={
                "status": "success",
                "message": "Secret created successfully",
                "secret": secret_data,
            },
        )
    except (PermissionError, ReservedSecretNameError) as e:  # #17099: 403 for a refused SYSTEM write; #17850: 409
        await audit_secret_op("CREATE", None, http_request, "denied", reason=type(e).__name__)
        raise error_for(e)
    except ValueError as e:
        await audit_secret_op("CREATE", None, http_request, "failed", reason=type(e).__name__)
        raise HTTPException(status_code=400, detail=REFUSAL_TEXT[400])
    except HTTPException:  # #16428: get_coordinator()'s 503 must not become the generic 500 below
        raise
    except Exception as e:
        await audit_secret_op("CREATE", None, http_request, "failed", reason=type(e).__name__)
        logger.error("Failed to create secret: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to create secret")


@router.get("/", response_model=DataResponse[SecretsListData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_secrets",
    error_code_prefix="SECRETS",
)
async def list_secrets(
    http_request: Request,
    chat_id: str | None = Query(None),
    scope: ChatSecretScope | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """List secrets with optional filtering (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        secrets = await asyncio.to_thread(secrets_manager.list_secrets, chat_id=chat_id, scope=scope)
        await audit_secret_op("LIST", None, http_request, count=len(secrets))
        content = {"secrets": secrets, "total_count": len(secrets), "filters": {"chat_id": chat_id, "scope": scope}}
        # #17099: admin callers also get SYSTEM-vault metadata (never values).
        _user = get_auth_middleware().get_user_from_request(http_request)
        system_vault = await list_system_vault_secrets(str((_user or {}).get("user_id", "unknown")))
        if system_vault is not None:
            content["system_vault"] = system_vault
        return JSONResponse(status_code=200, content=content)
    except Exception as e:
        # #19476: names the cause without a value (autobot_shared.security.failure_description).
        logger.error("Failed to list secrets: %s", describe_failure(e))
        raise HTTPException(status_code=500, detail="Failed to list secrets")


@router.get("/types", response_model=DataResponse[SecretTypesData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_secret_types",
    error_code_prefix="SECRETS",
)
async def get_secret_types(
    admin_check: bool = Depends(check_admin_permission),
):
    """Get available secret types (Issue #744: requires admin authentication)"""
    return JSONResponse(
        status_code=200,
        content={
            # #13846: ``concrete()``, not the whole enum — ANY is a requirement
            # wildcard and must never be offered as a storable type.
            "types": [{"value": t.value, "label": t.value.replace("_", " ").title()} for t in SecretType.concrete()],
            "scopes": [{"value": s.value, "label": s.value.title()} for s in ChatSecretScope],
        },
    )


@router.get("/status", response_model=SecretsStatusResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_secrets_status",
    error_code_prefix="SECRETS",
)
async def get_secrets_status(
    admin_check: bool = Depends(check_admin_permission),
):
    """Get secrets service status (Issue #744: requires admin authentication)"""
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        secrets = await asyncio.to_thread(secrets_manager._load_secrets)

        return {
            "status": "healthy",
            "service": "secrets_manager",
            "total_secrets": len(secrets),
            "storage_backend": "file",
            "encryption_enabled": True,  # Fernet symmetric encryption is used
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }
    except Exception as e:
        logger.error("Failed to get secrets status: %s", type(e).__name__)
        return {
            "status": "error",
            "service": "secrets_manager",
            "error": "Internal server error",
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }


@router.get("/stats", response_model=DataResponse[SecretsStatsData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_secrets_stats",
    error_code_prefix="SECRETS",
)
async def get_secrets_stats(
    admin_check: bool = Depends(check_admin_permission),
):
    """Get secrets statistics (Issue #744: requires admin authentication)"""
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        secrets = await asyncio.to_thread(secrets_manager._load_secrets)

        stats = {
            "total_secrets": len(secrets),
            "by_scope": {"chat": 0, "general": 0},
            "by_type": {},
            "by_chat": {},
            "expired_count": 0,
        }

        now = datetime.now(tz=timezone.utc)

        for secret_data in secrets.values():
            # Count by scope
            stats["by_scope"][secret_data["scope"]] += 1

            # Count by type
            secret_type = secret_data["type"]
            stats["by_type"][secret_type] = stats["by_type"].get(secret_type, 0) + 1

            # Count by chat (for chat-scoped secrets)
            if secret_data["scope"] == "chat" and secret_data.get("chat_id"):
                chat_id = secret_data["chat_id"]
                stats["by_chat"][chat_id] = stats["by_chat"].get(chat_id, 0) + 1

            # Count expired secrets
            if secret_data.get("expires_at"):
                expires_at = parse_utc_iso(secret_data["expires_at"])
                if expires_at < now:
                    stats["expired_count"] += 1

        return JSONResponse(status_code=200, content=stats)
    except Exception as e:
        logger.error("Failed to get secrets stats: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to get stats")


@router.get("/{secret_id}", response_model=DataResponse[SecretCreatedData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_secret",
    error_code_prefix="SECRETS",
)
async def get_secret(
    secret_id: str,
    http_request: Request,
    chat_id: str | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """Get a specific secret with its value (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    try:
        _user = get_auth_middleware().get_user_from_request(http_request)
        owner_id = str((_user or {}).get("user_id", "unknown"))
        secret = await _get_secret_dual_read(secret_id, chat_id, owner_id)
        if not secret:
            await audit_secret_op("ACCESS", secret_id, http_request, "failed", reason="not_found")
            raise HTTPException(status_code=404, detail=REFUSAL_TEXT[404])
        # Issue #608: Track secret usage in memory graph when accessed within a chat
        if chat_id:
            memory_graph: AutoBotMemoryGraph | None = getattr(http_request.app.state, "memory_graph", None)
            if memory_graph:
                try:
                    await memory_graph.create_secret_entity(
                        name=secret.get("name", secret_id),
                        secret_type=secret.get("type", "other"),
                        owner_id=secret.get("chat_id") or "system",
                        scope="session" if secret.get("scope") == "chat" else "user",
                        session_id=chat_id,
                        org_id=(_user or {}).get("org_id") or None,
                        metadata={
                            "secret_id": secret_id[:8] + "...",
                            "accessed_via": "api",
                            "original_scope": secret.get("scope"),
                        },
                    )
                    logger.debug("Created secret entity (ref: %s) in session %s", secret_log_ref(secret_id), chat_id)
                except Exception as graph_err:
                    logger.warning("[Issue #608] Failed to create secret entity: %s", describe_failure(graph_err))

        await audit_secret_op("ACCESS", secret_id, http_request, reason="value_retrieved")
        return JSONResponse(status_code=200, content=secret)
    except PermissionError:
        await audit_secret_op("ACCESS", secret_id, http_request, "denied", reason="permission_denied")
        raise HTTPException(status_code=403, detail=REFUSAL_TEXT[403])
    except HTTPException:
        raise
    except Exception as e:
        await audit_secret_op("ACCESS", secret_id, http_request, "failed", reason=type(e).__name__)
        logger.error("Failed to get secret: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to get secret")


async def _rotate_secret(secret_id: str, request: SecretUpdateRequest, chat_id, owner_id: str, headers) -> dict:
    """Apply the update in the store that holds the secret and return its response data; 404 when none does."""
    secret = await asyncio.to_thread(secrets_manager.update_secret, secret_id, request, chat_id=chat_id)
    if secret:
        return secret.model_dump(mode="json")  # one serialization for the cache, the file and every response (#19476)
    if system_data := await rotate_system_vault_secret(secret_id, request, owner_id, headers):
        return system_data  # #17099/#17731: a SYSTEM secret lives in the vault; rotate it there
    if request.credentials:  # #16428: not a legacy secret; rotate it in ConnectorCredentialStore (#13632)
        try:
            await get_credential_store().rotate(secret_id, request.credentials, owner_id)
        except LookupError:
            raise HTTPException(status_code=404, detail=REFUSAL_TEXT[404])  # recorded as not_found by the route
        return await _get_connector_bridged_secret(secret_id, owner_id)
    raise HTTPException(status_code=404, detail=REFUSAL_TEXT[404])  # recorded as not_found by the route


async def _audit_update_attempt(secret_id: str, request, chat_id, owner_id: str, http_request: Request) -> None:
    """The attempt row before a value or credentials are replaced (#20557: none is replaced without its record)."""
    if request.value or request.credentials:
        name = await attempted_secret_name(secret_id, request, chat_id, owner_id, secrets_manager.list_secrets)
        await audit_secret_op("UPDATE", secret_id, http_request, "attempted", phase="before_write", name=name)


@router.put("/{secret_id}", response_model=DataResponse[SecretCreatedData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_secret",
    error_code_prefix="SECRETS",
)
async def update_secret(
    secret_id: str,
    request: SecretUpdateRequest,
    http_request: Request,
    chat_id: str | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """Update a secret's metadata (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    owner_id = remember_actor(http_request, get_auth_middleware().get_user_from_request(http_request))
    try:
        await _audit_update_attempt(secret_id, request, chat_id, owner_id, http_request)
        secret_data = await _rotate_secret(secret_id, request, chat_id, owner_id, http_request.headers)
        await audit_secret_op("UPDATE", secret_id, http_request, phase="completed", name=secret_name_of(secret_data))
        content = {"status": "success", "message": "Secret updated successfully", "secret": secret_data}
        return JSONResponse(status_code=200, content=content)
    except PermissionError:
        await audit_secret_op("UPDATE", secret_id, http_request, "denied", reason="permission_denied")
        raise HTTPException(status_code=403, detail=REFUSAL_TEXT[403])
    except ValueError as e:  # #16428: rotate()'s merged-bundle validation failure: a bad request
        await audit_secret_op("UPDATE", secret_id, http_request, "failed", reason=type(e).__name__)
        raise HTTPException(status_code=400, detail=REFUSAL_TEXT[400])
    except HTTPException as exc:  # #22190: a refusal (the vault's, or a 404) leaves the attempt its outcome row
        result, reason = update_outcome_for(exc)
        await audit_secret_op("UPDATE", secret_id, http_request, result, reason=reason)
        raise
    except Exception as e:
        await audit_secret_op("UPDATE", secret_id, http_request, "failed", reason=type(e).__name__)
        logger.error("Failed to update secret: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to update secret")


@router.delete("/{secret_id}", response_model=DataResponse[SecretCreatedData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_secret",
    error_code_prefix="SECRETS",
)
async def delete_secret(
    secret_id: str,
    http_request: Request,
    chat_id: str | None = Query(None),
    dependents_digest: str | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """Delete a secret (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    intent_recorded = False
    try:
        _user = get_auth_middleware().get_user_from_request(http_request)
        owner_id = remember_actor(http_request, _user)
        # #20557: the record comes first; a failed write stops the delete
        await audit_secret_op("DELETE", secret_id, http_request, "attempted", required=True, phase="before_write")
        intent_recorded = True
        success = await asyncio.to_thread(secrets_manager.delete_secret, secret_id, chat_id=chat_id)
        # #17099/#17731: a SYSTEM secret lives in the vault; delete it there too (409 while dependents exist).
        success = success or await delete_system_vault_secret(
            secret_id, owner_id, http_request.headers, dependents_digest
        )
        if not success:
            # #16428: revoke() is idempotent, so check existence first to 404 an unknown id.
            bridged = await _get_connector_bridged_secret(secret_id, owner_id)
            if bridged is None:
                raise HTTPException(status_code=404, detail=REFUSAL_TEXT[404])
            await get_credential_store().revoke(secret_id, owner_id)

        audit_record(
            user_id=str((_user or {}).get("user_id", "unknown")),
            action=AuditAction.API_KEY_REVOKE,
            resource_type="secret",
            resource_id=secret_id,
            ip_address=http_request.client.host if http_request.client else "unknown",
            session_id=None,
            outcome="success",
        )
        await audit_secret_op("DELETE", secret_id, http_request, phase="completed")  # #20557: the outcome
        return JSONResponse(status_code=200, content={"status": "success", "message": "Secret deleted successfully"})
    except Exception as exc:  # #21204: every failure leaves an outcome after the intent (secrets_delete_outcome)
        raise await record_delete_failure(
            audit_secret_op, secret_id, http_request, exc, intent_recorded=intent_recorded
        )


@router.post("/transfer", response_model=DataResponse[SecretTransferData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="transfer_secrets",
    error_code_prefix="SECRETS",
)
async def transfer_secrets(
    request: SecretTransferRequest,
    http_request: Request,
    chat_id: str | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """Transfer secrets between scopes (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        result = await asyncio.to_thread(secrets_manager.transfer_secrets, request, chat_id=chat_id)
        await audit_secret_op(
            "TRANSFER",
            None,
            http_request,
            refs=",".join(secret_log_ref(i) for i in result.get("transferred", [])),
            to=str(request.target_scope),
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "success",
                "message": (
                    f"Transfer completed: {result['total_requested']} requested, "
                    f"{len(result['transferred'])} transferred"
                ),
                "result": result,
            },
        )
    except Exception as e:
        await audit_secret_op("TRANSFER", None, http_request, "failed", reason=type(e).__name__)
        logger.error("Failed to transfer secrets: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to transfer secrets")


@router.get("/chat/{chat_id}/cleanup", response_model=DataResponse[ChatSecretsDeleteData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_chat_cleanup_info",
    error_code_prefix="SECRETS",
)
async def get_chat_cleanup_info(
    chat_id: str,
    admin_check: bool = Depends(check_admin_permission),
):
    """Get information about secrets affected by chat deletion (Issue #744: requires admin auth)"""
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        info = await asyncio.to_thread(secrets_manager.cleanup_chat_secrets, chat_id)
        return JSONResponse(status_code=200, content=info)
    except Exception as e:
        logger.error("Failed to get chat cleanup info: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to get cleanup info")


@router.delete("/chat/{chat_id}", response_model=DataResponse[ChatSecretsDeleteData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_chat_secrets",
    error_code_prefix="SECRETS",
)
async def delete_chat_secrets(
    chat_id: str,
    http_request: Request,
    secret_ids: List[str] | None = Query(None),
    admin_check: bool = Depends(check_admin_permission),
):
    """Delete secrets for a specific chat (Issue #744: requires admin authentication)"""
    await check_rate_limit(http_request)
    try:
        # Issue #666: Wrap blocking file I/O in asyncio.to_thread
        result = await asyncio.to_thread(secrets_manager.delete_chat_secrets, chat_id, secret_ids)
        deleted_ids = [s.get("id", "unknown") for s in result.get("deleted_secrets", [])]
        await audit_secret_op(
            "BULK_DELETE",
            None,
            http_request,
            refs=",".join(secret_log_ref(i) for i in deleted_ids),
            chat=chat_id,
            count=result["total_deleted"],
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "success",
                "message": (f"Deleted {result['total_deleted']} secrets for chat {chat_id}"),
                "result": result,
            },
        )
    except Exception as e:
        await audit_secret_op("BULK_DELETE", None, http_request, "failed", reason=type(e).__name__)
        logger.error("Failed to delete chat secrets: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to delete chat secrets")
