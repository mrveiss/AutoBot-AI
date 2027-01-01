#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
LLM and model configuration management.
"""

import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
from copy import deepcopy
from typing import Any, Callable, Dict, Tuple

from autobot_shared.generated_file_output import exclusive_file_lock
from autobot_shared.ollama_urls import PATH_OLLAMA_GENERATE, ollama_generate_url
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import ModelConstants
from autobot_shared.ssot_ollama_host import (
    GPU_ENDPOINT_SETTING,
    chosen_ollama_host,
    configured_ollama_url,
    route_ollama_url,
)
from config.loader import require_loadable
from config.sync_ops import reload_if_repaired, restored_on_failure
from services.config_write_lock import locked_config_write

logger = logging.getLogger(__name__)


def _selected(entry: Any) -> str:
    """The model a provider entry names: ``selected_model``, else ``model``, else ""."""
    entry = entry if isinstance(entry, dict) else {}
    return str(entry.get("selected_model") or entry.get("model") or "")


def resolve_active_llm(llm_config: Dict[str, Any]) -> Tuple[str, str]:
    """The active ``(provider, model)`` of a :meth:`get_llm_config` result (#18215).

    The one place that decides "active", mirroring the Settings panel's
    ``getCurrentLLMDisplay``: ``unified.provider_type`` picks ``local`` (default) or
    ``cloud``; that side's ``provider`` (``ollama`` / ``openai`` by default) names the entry
    under ``providers``, whose ``selected_model`` (or ``model``) is the model.  Local ollama
    reuses ``llm_config["ollama"]["selected_model"]``, which ``get_selected_model`` already
    resolved (config, then env, then the default constant), and the default constant stands in
    only there.  Any other provider with no model yields "": SettingsPanel.vue:369/373 shows its
    "Not selected" placeholder, never another provider's default.
    """
    from constants.model_constants import ModelConstants

    unified = llm_config.get("unified") or {}
    side = "cloud" if unified.get("provider_type") == "cloud" else "local"
    section = unified.get(side) or {}
    provider = section.get("provider") or ("openai" if side == "cloud" else "ollama")
    if side == "local" and provider == "ollama":
        return provider, (llm_config.get("ollama") or {}).get("selected_model") or ModelConstants.DEFAULT_OLLAMA_MODEL
    return provider, _selected((section.get("providers") or {}).get(provider))


def gpu_ollama_url(ollama_cfg: Dict[str, Any]) -> str | None:
    """The URL ``backend.llm.ollama.gpu_endpoint`` dials: one reading, for the router and the egress list (#23916)."""
    return route_ollama_url(config, ollama_cfg.get("gpu_endpoint"), GPU_ENDPOINT_SETTING)


def default_ollama_url(get_manager: Callable[[], Any]) -> str:
    """The address chat's workflow dials by default (#23916): ``config.yaml`` first, then the SSOT's.

    For the provider and adapter registrations, which go ahead when ``config.yaml`` cannot be read.
    """
    try:
        return get_manager().resolve_default_ollama_endpoint()
    except Exception as exc:
        from autobot_shared.security.failure_description import describe_failure  # lazy: config init path

        logger.warning("Ollama address from config.yaml unreadable, using the SSOT's: %s", describe_failure(exc))
        return config.ollama_url


class ModelConfigMixin:
    """Mixin providing LLM and model configuration management"""

    def get_default_llm_model(self) -> str:
        """Get default LLM model. Alias for get_selected_model (#1433)."""
        return self.get_selected_model()

    def get_selected_model(self) -> str:
        """Get the currently selected model from config.yaml (CRITICAL FIX)"""
        # This is the key method that was broken in the original global_config_manager
        # It must read from config.yaml, NOT return hardcoded values

        selected_model = self.get_nested("backend.llm.local.providers.ollama.selected_model")

        if selected_model:
            logger.info("UNIFIED CONFIG: Selected model from config.yaml: %s", selected_model)
            return selected_model

        # Only fall back to environment if config.yaml doesn't have the value
        env_model = config.default_llm_model
        if env_model:
            logger.info("UNIFIED CONFIG: Selected model from environment: %s", env_model)
            return env_model

        # Final fallback - use centralized constant (lazy import to avoid circular dep)
        from constants.model_constants import ModelConstants

        fallback_model = ModelConstants.DEFAULT_OLLAMA_MODEL
        logger.warning("UNIFIED CONFIG: No model configured, using fallback: %s", fallback_model)
        return fallback_model

    @locked_config_write
    def update_llm_model(self, model_name: str) -> None:
        """Update the selected LLM model in config.yaml (GUI integration)"""
        logger.info("UNIFIED CONFIG: Updating selected model to '%s'", model_name)

        # The set and both saves run under one hold of the locks (#23721). The YAML file lock comes first, as in
        # ConfigService: taking it inside settings_write() would reverse the order and could deadlock.
        # If either save fails, both files are put back, so the model reported as failed never takes effect.
        with exclusive_file_lock(self.base_config_file):
            require_loadable(self.base_config_file)  # before either save, so a refusal writes neither (#23738)
            reload_if_repaired(self)  # before the set, which a reload would drop
            with (
                self.settings_write(),
                restored_on_failure(self.settings_file),
                restored_on_failure(self.base_config_file),
            ):
                self.set_nested("backend.llm.local.providers.ollama.selected_model", model_name)
                self.save_config_to_yaml()  # before save_settings, which forgets what was set
                self.save_settings()

        logger.info("Model updated to '%s' in unified configuration", model_name)

    def _create_default_llm_structure(self) -> Dict[str, Any]:
        """
        Create default LLM configuration structure.

        Returns default backend.llm configuration with Ollama provider settings.
        Issue #620.
        """
        local_host = config.ollama_url
        return {
            "provider_type": "local",
            "local": {
                "provider": ModelConstants.PROVIDER_OLLAMA,
                "providers": {
                    ModelConstants.PROVIDER_OLLAMA: {
                        "selected_model": self.get_selected_model(),
                        "models": [],
                        "endpoint": ollama_generate_url(local_host),
                        "host": local_host,
                    }
                },
            },
        }

    def get_ollama_endpoint_for_model(self, model_name: str) -> str:
        """Get Ollama endpoint routed by model name (#1070).

        Checks backend.llm.ollama.gpu_endpoint and gpu_models in
        config.yaml. Falls back to the default endpoint when GPU
        routing is not configured or the model is not in gpu_models.

        Args:
            model_name: Ollama model name (e.g. 'qwen3.5:9b')

        Returns:
            Ollama base URL (no /api/generate suffix)
        """
        ollama_cfg = self.get_nested("backend.llm.ollama", {})
        gpu_models = ollama_cfg.get("gpu_models", [])
        if gpu_models and model_name.strip().lower() in {m.strip().lower() for m in gpu_models if m}:
            url = gpu_ollama_url(ollama_cfg)
            if url:
                return url
        # Fall back to default endpoint
        return self.resolve_default_ollama_endpoint()

    def _default_ollama_url(self, last_resort: Any = None) -> str:
        """``config.ollama_url``; when that is only the shipped default, the chosen or ``config.yaml`` host, and
        when that says nothing either, *last_resort* (the legacy endpoint in the defaults' shape).

        A host named by ``AUTOBOT_OLLAMA_HOST`` is a choice even when it is the default, so no *last_resort*
        replaces it. A default-shaped ``config.yaml`` or registry host is not one.
        """
        if configured_ollama_url(config, config.ollama_url, "ollama_url"):
            return config.ollama_url
        chosen = chosen_ollama_host(config)
        host, port = chosen or self.get_host("ollama"), self.get_port("ollama")
        url = configured_ollama_url(config, host, "infrastructure.hosts.ollama", port)
        if not url and not chosen:
            url = configured_ollama_url(config, last_resort, "backend.llm.local.providers.ollama.endpoint")
        return url or config.ollama_url

    def resolve_default_ollama_endpoint(self) -> str:
        """Get the default (CPU) Ollama endpoint URL: what chat and ``LLMService`` dial (#23916)."""
        return self._resolve_ollama_endpoint(self.get_nested("backend.llm", {}) or {})

    def _resolve_ollama_endpoint(self, backend_llm: Dict[str, Any]) -> str:
        """
        The default Ollama endpoint: the one order both the model router and the settings view use (#18357).

        A typed ``backend.llm.ollama.endpoint``, then a typed legacy ``local.providers`` one, then
        ``_default_ollama_url``. The defaults write the legacy key as a ``/api/generate`` URL and ``config.yaml``
        may hold a dump of them, so that shape does not count as typed there: it is only the last resort, which
        keeps an installation whose one remote address is there.

        Args:
            backend_llm: Backend LLM configuration dictionary.

        Returns:
            Ollama endpoint URL string.
        """
        flat = (backend_llm.get("ollama") or {}).get("endpoint")
        legacy = backend_llm.get("local", {}).get("providers", {}).get("ollama", {}).get("endpoint")
        dumped = None
        if str(legacy).rstrip("/").endswith(PATH_OLLAMA_GENERATE):
            dumped, legacy = legacy, None
        for name, value in (
            ("backend.llm.ollama.endpoint", flat),
            ("backend.llm.local.providers.ollama.endpoint", legacy),
        ):
            url = configured_ollama_url(config, value, name)
            if url:
                return url
        return self._default_ollama_url(dumped)

    def get_llm_config(self) -> Dict[str, Any]:
        """Get LLM configuration with correct model reading"""
        # A copy: filling in defaults below must not become a change the next save writes (#23725)
        with self._get_sync_lock():  # no writer may change the section while it is being copied
            backend_llm = deepcopy(self.get_nested("backend.llm", {}))

        # Ensure we have proper structure
        if not backend_llm:
            backend_llm = self._create_default_llm_structure()

        # CRITICAL: Always use the selected model from config, not hardcoded values
        selected_model = self.get_selected_model()
        if backend_llm.get("local", {}).get("providers", {}).get("ollama"):
            backend_llm["local"]["providers"]["ollama"]["selected_model"] = selected_model

        # Build Ollama endpoint from config instead of hardcoded IP
        ollama_endpoint = self._resolve_ollama_endpoint(backend_llm)

        # Return legacy-compatible format for existing code
        return {
            "ollama": {
                "selected_model": selected_model,
                "models": (backend_llm.get("local", {}).get("providers", {}).get("ollama", {}).get("models", [])),
                "endpoint": ollama_endpoint,
            },
            "unified": backend_llm,  # New unified format
        }
