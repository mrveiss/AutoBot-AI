# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM LLM Configuration API Routes (#2371)

Admin-only endpoints for managing LLM provider configuration.
Config is stored in the Setting table and pushed to fleet nodes via Ansible.
"""

import json
import logging
import uuid
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from autobot_shared.auth.permissions import Permission
from autobot_shared.ollama_urls import ollama_tags_url
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.ssot_constants import model_config
from models.database import Setting
from services import slm_vault
from services.auth import require_permission
from services.database import get_db
from services.encryption import decrypt_data
from services.llm_default_models import default_llm_models
from services.pending_backend_copy_deletes import drain_pending_quietly, record_pending
from services.role_settings import (
    apply_role_config,
    refuse_secret_named_vars,
    register_role_vars_provider,
    upsert_setting,
)
from services.slm_vault import SlmVaultError
from user_management.services.llm_secrets import (
    MaskedKeySubmitted,
    ProviderNameTooLong,
    delete_provider_legacy_copy,
    delete_provider_vault_row,
    has_stored_key,
    merge_provider_secret,
    public_provider_view,
    retrieve_provider_api_key,
)
from user_management.services.vault_client import VaultClientError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings/admin/llm", tags=["llm-config"])

# Setting key prefix for LLM config
_PREFIX = "llm_"

# ``api_key`` is write-only. ``public_provider_view`` drops it, but the model
# refills its "" default, so both responses also exclude the field itself (#17826).
_NO_PROVIDER_KEYS = {"config": {"providers": {"__all__": {"api_key"}}}}


class LLMProviderConfig(BaseModel):
    """Configuration for a single LLM provider."""

    name: str
    enabled: bool = False
    api_key: str = ""
    endpoint: str = ""
    model: str = ""
    temperature: float = Field(default=model_config.DEFAULT_TEMPERATURE, ge=0.0, le=2.0)  # #19730
    max_tokens: int = Field(default=model_config.DEFAULT_MAX_TOKENS, ge=1, le=128000)  # #19730
    api_key_set: bool = Field(default=False, description="Whether a key is stored; read-only, ignored on save")


class SlmLLMConfig(BaseModel):
    """Full LLM configuration stored in SLM settings."""

    active_provider: str = "ollama"
    providers: List[LLMProviderConfig] = []
    # Ollama server settings (pushed via Ansible)
    ollama_host: str = "0.0.0.0"  # nosec B104  # intentional bind to all interfaces for service/test
    ollama_port: int = 11434
    gpu_models: List[str] = []
    cpu_models: List[str] = []
    max_loaded_models: int = 5
    num_parallel: int = 4
    keep_alive: str = "10m"
    flash_attention: bool = True
    kv_cache_type: str = "q8_0"


class SlmLLMConfigResponse(BaseModel):
    """Response wrapper for LLM config."""

    config: SlmLLMConfig
    message: str = "OK"


class LLMTestRequest(BaseModel):
    """Request to test an LLM provider connection."""

    provider: str
    endpoint: str = ""
    api_key: str = ""
    model: str = ""


class LLMTestResponse(BaseModel):
    """Result of an LLM provider connection test."""

    success: bool
    message: str
    provider: str
    latency_ms: float | None = None


class LLMApplyRequest(BaseModel):
    """Request to push LLM config to fleet nodes."""

    node_ids: List[str] | None = None


class LLMApplyResponse(BaseModel):
    """Result of applying LLM config to fleet."""

    success: bool
    message: str
    node_count: int
    output: str | None = None


def _decrypt_provider_key(encrypted_key: str) -> str:
    """Decrypt a legacy inline-encrypted provider API key. Helper for _load_llm_config (#2371)."""
    if not encrypted_key:
        return ""
    try:
        return decrypt_data(encrypted_key)
    except Exception:
        return encrypted_key


async def _load_llm_config(db: AsyncSession) -> SlmLLMConfig:
    """Load LLM config from Setting table.

    Provider API keys are never loaded: every entry goes through
    ``public_provider_view``, so nothing built from this can carry a key to a
    client (#17826). Helper for get/put endpoints (Issue #2371).
    """
    return _config_from_rows(await _llm_rows(db))


async def _llm_rows(db: AsyncSession) -> Dict[str, str]:
    """Every stored ``llm_*`` setting by key. Helper for _load_llm_config and the role vars provider."""
    result = await db.execute(select(Setting).where(Setting.key.startswith(_PREFIX)))
    return {s.key: s.value for s in result.scalars().all()}


def _config_from_rows(rows: Dict[str, str]) -> SlmLLMConfig:
    """The config the stored rows describe; provider keys are dropped as in ``_load_llm_config`` (#17826)."""
    providers = [LLMProviderConfig(**public_provider_view(p)) for p in _stored_providers(rows).values()]
    return SlmLLMConfig(providers=providers, **_ollama_settings(rows))


def _json_list(rows: Dict[str, str], key: str) -> List[str]:
    raw = rows.get(key)
    return json.loads(raw) if raw else []


def _ollama_settings(rows: Dict[str, str]) -> dict:
    """Every non-provider SlmLLMConfig field from Setting rows. Helper for _load_llm_config."""
    return dict(
        active_provider=rows.get("llm_active_provider", "ollama"),
        ollama_host=rows.get(
            "llm_ollama_host",
            # Intentional bind to all interfaces for service/test.
            "0.0.0.0",  # nosec B104
        ),
        ollama_port=int(rows.get("llm_ollama_port", "11434")),
        # #19862: no saved choice, or an empty one, means the role's defaults; Apply never sends an empty list.
        gpu_models=_json_list(rows, "llm_gpu_models") or default_llm_models()[0],
        cpu_models=_json_list(rows, "llm_cpu_models") or default_llm_models()[1],
        max_loaded_models=int(rows.get("llm_max_loaded_models", "5")),
        num_parallel=int(rows.get("llm_num_parallel", "4")),
        keep_alive=rows.get("llm_keep_alive", "10m"),
        flash_attention=rows.get("llm_flash_attention", "true").lower() == "true",
        kv_cache_type=rows.get("llm_kv_cache_type", "q8_0"),
    )


def _stored_providers(rows: Dict[str, str]) -> Dict[str, dict]:
    """Stored provider entries by name, secret references included (#17826)."""
    raw = rows.get("llm_providers")
    return {p.get("name", ""): p for p in json.loads(raw)} if raw else {}


async def _load_stored_providers(db: AsyncSession) -> Dict[str, dict]:
    """The stored provider entries by name, secret references included. Helper for _merge_providers."""
    result = await db.execute(select(Setting).where(Setting.key == "llm_providers"))
    return _stored_providers({s.key: s.value for s in result.scalars().all()})


def _require_unique_names(providers: List[LLMProviderConfig]) -> None:
    """422 unless every provider name is present and unique. Helper for _merge_providers."""
    names = [p.name for p in providers]
    if not all(names) or len(set(names)) != len(names):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="provider names must be unique and non-empty"
        )


async def _merge_providers(
    db: AsyncSession, providers: List[LLMProviderConfig], actor: str | None = None
) -> List[dict]:
    """Resolve submitted providers against the stored ones. Helper for save_llm_config.

    A provider submitted without a key keeps its stored secret untouched; a
    display mask is refused with 422 rather than written as a key (#17826).
    Secrets are matched to providers by name, so names must be present and
    unique -- two entries sharing one would share, and overwrite, one secret.
    """
    _require_unique_names(providers)
    stored = await _load_stored_providers(db)
    _refuse_unmatched_rename(stored, providers)
    _refuse_moved_key(stored, providers)
    try:
        # the request's session: every provider's key commits or rolls back with the save, never one by one
        merged = [
            await merge_provider_secret(p.name, p.model_dump(), stored.get(p.name), actor=actor, db=db)
            for p in providers
        ]
    except (MaskedKeySubmitted, ProviderNameTooLong) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    except VaultClientError as exc:
        logger.error("LLM config save: secrets vault unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="secrets vault unavailable"
        ) from exc
    await _delete_dropped_keys(db, stored, providers, actor)
    return merged


def _refuse_unmatched_rename(stored: Dict[str, dict], providers: List[LLMProviderConfig]) -> None:
    """409 when a save drops a keyed provider and adds a keyless one: a rename cannot be told from remove+add.

    The request carries no stable id or previous name, so the key is not carried over to the new name; the
    admin re-enters it, and the old entry's key is deleted by the same save (#17858).
    """
    names = {p.name for p in providers}
    dropped_keyed = [n for n, entry in stored.items() if n not in names and has_stored_key(entry)]
    added_keyless = [p.name for p in providers if p.name not in stored and not p.api_key]
    if dropped_keyed and added_keyless:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="a provider with a stored key was removed while a keyless one was added; if this is a rename, "
            "enter the key again under the new name in the same save; otherwise save the removal first",
        )


def _refuse_moved_key(stored: Dict[str, dict], providers: List[LLMProviderConfig]) -> None:
    """409 when a save gives a provider another endpoint and would carry its stored key along (#17845).

    The Test button sends the stored key to the stored endpoint, so a new endpoint needs the key entered with it.
    """
    for p in providers:
        entry = stored.get(p.name) or {}
        if has_stored_key(entry) and not p.api_key and p.endpoint != (entry.get("endpoint") or ""):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"provider {p.name!r} has a stored key for another endpoint; enter the key again to change it",
            )


async def _delete_dropped_keys(
    db: AsyncSession, stored: Dict[str, dict], providers: List[LLMProviderConfig], actor: str | None
) -> None:
    """Delete the key each dropped provider's stored entry references, in the save's session (#17858).

    An admin removing a provider is a human-initiated credential delete. Only what the entry references is
    deleted. Every dropped provider's vault row goes in the save's session, so it commits or rolls back with
    the save. The earlier main-backend copies are external and a rollback cannot undo them, so they are only
    RECORDED here, as pending rows in the same transaction (#23200); ``save_llm_config`` performs them after the
    commit. A refusal rolls the session back and answers 503, and nothing external has been deleted.
    """
    names = {p.name for p in providers}
    dropped = [(name, dict(entry)) for name, entry in stored.items() if name not in names]
    copies: list[tuple[str, uuid.UUID]] = []
    try:
        removed = [await delete_provider_vault_row(n, e, actor=actor, db=db) for n, e in dropped]
        for (name, entry), row_removed in zip(dropped, removed):
            found: list[uuid.UUID] = []
            await delete_provider_legacy_copy(
                name, entry, vault_row_removed=row_removed, actor=actor, db=db, deferred=found
            )
            copies.extend((name, copy_id) for copy_id in found)
    except (SlmVaultError, VaultClientError) as exc:
        logger.error("LLM config save: removing a dropped provider's key failed: %s", type(exc).__name__)
        await db.rollback()
        if isinstance(exc, SlmVaultError):
            raise slm_vault.refusal_http(exc) from exc
        raise slm_vault.earlier_copy_refusal(exc) from exc
    for name, copy_id in copies:
        await record_pending(db, copy_id, name, actor)


@router.get("", response_model=SlmLLMConfigResponse, response_model_exclude=_NO_PROVIDER_KEYS)
async def get_llm_config(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_READ))],
) -> SlmLLMConfigResponse:
    """Get current LLM configuration (admin only).

    API keys are omitted from the response, never masked. Before #17826 a mask
    round-tripped back as a value and overwrote every stored key on save; a
    submitted mask is now refused with 422.
    """
    return SlmLLMConfigResponse(config=await _load_llm_config(db))


def _settings_map(config: SlmLLMConfig, providers_data: object) -> dict[str, tuple[str, str]]:
    """Each ``system_settings`` key a save writes, as (value, description)."""
    return {
        "llm_active_provider": (config.active_provider, "Active LLM provider"),
        "llm_providers": (
            json.dumps(providers_data),
            "LLM providers (JSON, keys encrypted)",
        ),
        "llm_ollama_host": (config.ollama_host, "Ollama listen host"),
        "llm_ollama_port": (str(config.ollama_port), "Ollama listen port"),
        "llm_gpu_models": (json.dumps(config.gpu_models), "GPU model list (JSON)"),
        "llm_cpu_models": (json.dumps(config.cpu_models), "CPU model list (JSON)"),
        "llm_max_loaded_models": (
            str(config.max_loaded_models),
            "Max models hot in RAM",
        ),
        "llm_num_parallel": (str(config.num_parallel), "Concurrent requests per model"),
        "llm_keep_alive": (config.keep_alive, "Model idle timeout"),
        "llm_flash_attention": (str(config.flash_attention).lower(), "Flash attention"),
        "llm_kv_cache_type": (config.kv_cache_type, "KV cache quantization type"),
    }


@router.put("", response_model=SlmLLMConfigResponse, response_model_exclude=_NO_PROVIDER_KEYS)
async def save_llm_config(
    config: SlmLLMConfig,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> SlmLLMConfigResponse:
    """Save LLM configuration (admin only).

    A provider's ``api_key`` is write-only: send one to set or rotate it, send
    none to leave the stored key untouched. Keys go to the SLM's own vault (#22630); a save
    that cannot reach it fails with 503 instead of storing the key inline.
    """
    refuse_secret_named_vars("llm", _llm_role_vars(config))  # #23461: never shadow a secret var
    providers_data = await _merge_providers(db, config.providers, str(user.get("sub") or "") or None)

    settings_map = _settings_map(config, providers_data)
    for key, (value, desc) in settings_map.items():
        await upsert_setting(db, key, value, desc)

    await db.commit()
    await drain_pending_quietly(bounded=True)  # the external copy deletes, only now the save is durable (#23200)
    logger.info(
        "LLM config saved: provider=%s models=%d+%d",
        config.active_provider,
        len(config.gpu_models),
        len(config.cpu_models),
    )
    return SlmLLMConfigResponse(config=await _load_llm_config(db), message="Configuration saved")


async def _test_ollama(endpoint: str) -> LLMTestResponse:
    """Test Ollama connection. Helper for test_llm_connection (#2371)."""
    import time

    import httpx

    url = ollama_tags_url(endpoint)
    try:
        t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=_ssot_config.timeout.http) as client:
            resp = await client.get(url)
        latency = (time.monotonic() - t0) * 1000
        if resp.status_code == 200:
            model_count = len(resp.json().get("models", []))
            return LLMTestResponse(
                success=True,
                message=f"Connected. {model_count} models available.",
                provider="ollama",
                latency_ms=round(latency, 1),
            )
        return LLMTestResponse(success=False, message=f"HTTP {resp.status_code}", provider="ollama")
    except Exception:
        return LLMTestResponse(success=False, message="Connection failed", provider="ollama")


async def _test_cloud_provider(provider: str, endpoint: str, api_key: str) -> LLMTestResponse:
    """Test cloud provider connection. Helper for test_llm_connection (#2371)."""
    import time

    import httpx

    try:
        t0 = time.monotonic()
        headers: Dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with httpx.AsyncClient(timeout=_ssot_config.timeout.http) as client:
            resp = await client.get(f"{endpoint.rstrip('/')}/models", headers=headers)
        latency = (time.monotonic() - t0) * 1000
        if resp.status_code == 200:
            return LLMTestResponse(
                success=True,
                message="Connected successfully.",
                provider=provider,
                latency_ms=round(latency, 1),
            )
        return LLMTestResponse(
            success=False,
            message=f"HTTP {resp.status_code}",
            provider=provider,
        )
    except Exception:
        return LLMTestResponse(success=False, message="Connection failed", provider=provider)


_ENDPOINT_DIFFERS = (
    "The endpoint differs from the saved one. Save the provider first, or enter its API key to test this endpoint."
)
_KEY_UNREADABLE = "The stored API key could not be read, so nothing was sent. Enter the key again and save it."


async def _saved_provider_key(db: AsyncSession, request: LLMTestRequest) -> tuple[str, str] | None:
    """The stored (endpoint, key) when the request names a saved provider and brings no key, else None (#17845).

    A stored key goes to the stored endpoint only: the route needs just the read permission, so sending it to an
    endpoint of the caller's choice would hand the key to that caller. The key is "" when it cannot be read.
    """
    stored = (await _load_stored_providers(db)).get(request.provider)
    if request.api_key or stored is None or not has_stored_key(stored):
        return None
    try:
        return stored.get("endpoint") or "", await retrieve_provider_api_key(request.provider, stored)
    except SlmVaultError as exc:
        raise slm_vault.refusal_http(exc) from exc
    except Exception as exc:  # an earlier version's copy: its backend is unreachable, or it cannot be decrypted
        logger.error("LLM test: the stored key could not be read provider=%s: %s", request.provider, type(exc).__name__)
        return stored.get("endpoint") or "", ""


@router.post("/test", response_model=LLMTestResponse)
async def test_llm_connection(
    request: LLMTestRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_READ))],
) -> LLMTestResponse:
    """Test LLM provider connection (admin only)."""
    provider = request.provider.lower()
    if provider == "ollama":
        endpoint = request.endpoint or _ssot_config.ollama_url
        return await _test_ollama(endpoint)

    endpoint, api_key = request.endpoint, request.api_key
    saved = await _saved_provider_key(db, request)
    if saved is not None:
        if endpoint and endpoint != saved[0]:
            return LLMTestResponse(success=False, message=_ENDPOINT_DIFFERS, provider=provider)
        endpoint, api_key = saved
        if not api_key:
            return LLMTestResponse(success=False, message=_KEY_UNREADABLE, provider=provider)
    if not endpoint:
        return LLMTestResponse(
            success=False,
            message="Endpoint URL required for cloud providers",
            provider=provider,
        )
    return await _test_cloud_provider(provider, endpoint, api_key)


def _llm_role_vars(config: SlmLLMConfig) -> Dict[str, object]:
    """The extra_vars of the Ansible ``llm`` role for ``config``; ``llm_pull_models`` is Apply-only."""
    return {
        "llm_host": config.ollama_host,
        "llm_port": config.ollama_port,
        "llm_gpu_models_csv": ",".join(config.gpu_models),
        "llm_cpu_models_csv": ",".join(config.cpu_models),
        "llm_max_loaded_models": config.max_loaded_models,
        "llm_num_parallel": config.num_parallel,
        "llm_keep_alive": config.keep_alive,
        "llm_flash_attention": config.flash_attention,
        "llm_kv_cache_type": config.kv_cache_type,
    }


def _every_run_role_vars(config: SlmLLMConfig) -> Dict[str, object]:
    """The vars every playbook run carries for ``config``: Apply's, plus the model lists as the lists the role reads.

    Only update-llm-config.yml converts ``llm_*_models_csv`` to lists; a deploy that includes the role directly
    reads ``llm_gpu_models`` / ``llm_cpu_models`` (roles/llm/tasks/main.yml), so those are emitted as lists too.
    In the Apply run they carry the same values the play converts from the CSV.
    """
    return {
        **_llm_role_vars(config),
        "llm_gpu_models": list(config.gpu_models),
        "llm_cpu_models": list(config.cpu_models),
    }


# Each stored row and the role var(s) it becomes. A row that is not stored emits nothing, so the role's own
# default applies; only an admin's saved choice is pinned onto every run (#23461).
_ROW_ROLE_VARS: Dict[str, tuple] = {
    "llm_ollama_host": ("llm_host",),
    "llm_ollama_port": ("llm_port",),
    "llm_gpu_models": ("llm_gpu_models", "llm_gpu_models_csv"),
    "llm_cpu_models": ("llm_cpu_models", "llm_cpu_models_csv"),
    "llm_max_loaded_models": ("llm_max_loaded_models",),
    "llm_num_parallel": ("llm_num_parallel",),
    "llm_keep_alive": ("llm_keep_alive",),
    "llm_flash_attention": ("llm_flash_attention",),
    "llm_kv_cache_type": ("llm_kv_cache_type",),
}
_LIST_ROWS = ("llm_gpu_models", "llm_cpu_models")


def _is_stored(rows: Dict[str, str], key: str) -> bool:
    """True when ``key`` holds a choice; an empty model list means the role's defaults (#19862)."""
    return bool(rows.get(key)) and (key not in _LIST_ROWS or bool(_json_list(rows, key)))


async def _stored_llm_role_vars(db: AsyncSession) -> Dict[str, object]:
    """The saved choices as ``llm`` role vars, for every playbook run (#23461): only vars whose row is stored."""
    rows = await _llm_rows(db)
    every = _every_run_role_vars(_config_from_rows(rows))
    return {var: every[var] for key, names in _ROW_ROLE_VARS.items() if _is_stored(rows, key) for var in names}


register_role_vars_provider("llm", _stored_llm_role_vars, [var for names in _ROW_ROLE_VARS.values() for var in names])


@router.post("/apply", response_model=LLMApplyResponse)
async def apply_llm_config(
    request: LLMApplyRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(require_permission(Permission.ADMIN_CONFIG_WRITE))],
) -> LLMApplyResponse:
    """Push LLM config to fleet nodes via Ansible (admin only)."""
    extra_vars = {**_llm_role_vars(await _load_llm_config(db)), "llm_pull_models": True}
    result = await apply_role_config(db, "playbooks/update-llm-config.yml", ["llm"], extra_vars, request.node_ids)
    return LLMApplyResponse(**result)
