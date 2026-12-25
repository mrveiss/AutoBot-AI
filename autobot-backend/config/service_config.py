#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Service, host, port, and URL configuration management.
"""

import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
import os
from typing import Any, Dict
from urllib.parse import urlparse

from autobot_shared.ollama_urls import ollama_base_url
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.ssot_constants import RetryConfig
from config.registry import ConfigRegistry
from constants.network_constants import NetworkConstants
from constants.path_constants import PATH

logger = logging.getLogger(__name__)

# Parse lmstudio host/port from ssot_config once at module load (#6000).
_lmstudio_parsed = urlparse(ssot_config.llm.lmstudio_host)
_LMSTUDIO_HOST = _lmstudio_parsed.hostname or "127.0.0.1"
_LMSTUDIO_PORT = _lmstudio_parsed.port or 1234

# Issue #380: Module-level maps to avoid repeated dictionary creation.
# #23610: they hold NetworkConstants attribute *names*; reading the value is a
# ConfigRegistry lookup (which dials Redis), so it happens per call, never at import.
_HOST_SERVICE_ATTRS = {
    "slm": "SLM_VM_IP",
    "backend": "MAIN_MACHINE_IP",
    "redis": "REDIS_VM_IP",
    "frontend": "FRONTEND_VM_IP",
    "npu_worker": "NPU_WORKER_VM_IP",
    "ai_stack": "AI_STACK_VM_IP",
    "browser": "BROWSER_VM_IP",
    "browser_service": "BROWSER_VM_IP",
}
_STATIC_HOSTS = {
    "openai": "api.openai.com",
    "anthropic": "api.anthropic.com",
    "vllm": "localhost",
    "lmstudio": _LMSTUDIO_HOST,
}

# Issue #1214: Ollama host is SLM-managed (not hardcoded to any VM) and resolved
# via ConfigRegistry, which checks Redis → env → registry_defaults behind its own
# TTL cache.
#
# Issue #12674: resolve it at call time, never at import. This module sits on the
# logging-manager init path, so a module-level ConfigRegistry.get() made merely
# importing anything that logs (e.g. utils.chromadb_client) open five blocking
# sync Redis connections and trip the 'main' circuit breaker before any Redis
# client method was ever called. Call-time resolution also lets an SLM host
# change take effect within the ConfigRegistry TTL instead of being frozen for
# the lifetime of the process.
_DYNAMIC_HOST_RESOLVERS = {
    "ollama": lambda: ConfigRegistry.get("vm.ollama", ssot_config.vm.ollama),
}

_PORT_SERVICE_ATTRS = {
    "slm": "SLM_PORT",
    "backend": "BACKEND_PORT",
    "redis": "REDIS_PORT",
    "frontend": "FRONTEND_PORT",
    "npu_worker": "NPU_WORKER_PORT",
    "ai_stack": "AI_STACK_PORT",
    "browser": "BROWSER_SERVICE_PORT",
    "ollama": "OLLAMA_PORT",
    "browser_service": "BROWSER_SERVICE_PORT",
}
_STATIC_PORTS = {
    "openai": 443,
    "anthropic": 443,
    "vllm": 8000,
    "lmstudio": _LMSTUDIO_PORT,
}


def _fallback_host(service: str) -> str:
    """The last-tier host for *service*, resolved now."""
    attr = _HOST_SERVICE_ATTRS.get(service)
    if attr:
        return getattr(NetworkConstants, attr)
    return _STATIC_HOSTS.get(service, "localhost")


def _fallback_port(service: str) -> int:
    """The last-tier port for *service*, resolved now."""
    attr = _PORT_SERVICE_ATTRS.get(service)
    if attr:
        return getattr(NetworkConstants, attr)
    return _STATIC_PORTS.get(service, 8000)


class ServiceConfigMixin:
    """Mixin providing service, host, port, and URL configuration"""

    def get_host(self, service: str) -> str:
        """
        Get host address for a service.

        Provides compatibility with config_helper.cfg.get_host()
        for config consolidation (Issue #63).

        Priority order:
        1. Environment variable AUTOBOT_{SERVICE}_HOST
        2. Config file infrastructure.hosts.{service}
        3. Call-time resolver for SLM-managed hosts (Issue #12674)
        4. Hardcoded fallback map

        Args:
            service: Service name (e.g., 'backend', 'redis', 'frontend', 'ollama')

        Returns:
            Host address string
        """
        # 1. Try environment variable first (highest priority)
        env_key = f"AUTOBOT_{service.upper()}_HOST"
        env_host = os.getenv(env_key)  # ssot-config-exempt: dynamic service-name env lookup
        if env_host:
            return env_host

        # 2. Try infrastructure.hosts from config file
        host = self.get_nested(f"infrastructure.hosts.{service}")
        if host:
            return host

        # 3. SLM-managed hosts resolve lazily, never at import time (Issue #12674)
        resolver = _DYNAMIC_HOST_RESOLVERS.get(service)
        if resolver is not None:
            return resolver()

        # 4. Fallback map (Issue #380)
        return _fallback_host(service)

    def get_port(self, service: str) -> int:
        """
        Get port number for a service.

        Provides compatibility with config_helper.cfg.get_port()
        for config consolidation (Issue #63).

        Priority order:
        1. Environment variable AUTOBOT_{SERVICE}_PORT
        2. Config file infrastructure.ports.{service}
        3. Hardcoded fallback map

        Args:
            service: Service name (e.g., 'backend', 'redis', 'frontend', 'ollama')

        Returns:
            Port number
        """
        # 1. Try environment variable first (highest priority)
        env_key = f"AUTOBOT_{service.upper()}_PORT"
        env_port = os.getenv(env_key)  # ssot-config-exempt: dynamic service-name env lookup
        if env_port:
            return int(env_port)

        # 2. Try infrastructure.ports from config file
        port = self.get_nested(f"infrastructure.ports.{service}")
        if port:
            return int(port)

        # 3. Fallback map (Issue #380)
        return _fallback_port(service)

    def get_service_url(self, service: str, endpoint: str = None) -> str:
        """
        Get full URL for a service with optional endpoint.

        Provides compatibility with config_helper.cfg.get_service_url()
        for config consolidation (Issue #63).

        Args:
            service: Service name (e.g., 'backend', 'redis', 'frontend')
            endpoint: Optional endpoint path to append

        Returns:
            Full service URL string
        """
        host = self.get_host(service)
        port = self.get_port(service)
        url = f"http://{host}:{port}"
        if endpoint:
            url = f"{url}/{endpoint.lstrip('/')}"
        return url

    def get_backend_config(self) -> Dict[str, Any]:
        """Get backend configuration with fallback defaults.

        #15051: callers read `host` and `port` -- the convention every sibling
        accessor here uses (`get_redis_config()`,
        `get_distributed_services_config()`). "server_host"/"server_port" are the
        BIND address (0.0.0.0 by default), not the DIAL address a caller would
        connect to. `get_host()` / `get_port()` are the canonical resolvers for
        the DIAL address (env var, `infrastructure.hosts.backend`, then the
        fallback map), so this wires them in rather than leaving every caller to
        reimplement the fallback.
        """
        backend_config = self.get_nested("backend", {})

        defaults = {
            "host": self.get_host("backend"),
            "port": self.get_port("backend"),
            "server_host": NetworkConstants.BIND_ALL_INTERFACES,
            "server_port": ssot_config.port.backend,
            "api_endpoint": (f"http://localhost:{ssot_config.port.backend}"),
            "timeout": 60,
            "max_retries": RetryConfig.DEFAULT_RETRIES,
            "streaming": False,
            "cors_origins": self.get_cors_origins(),
            "allowed_hosts": ["*"],
            "max_request_size": 10485760,  # 10MB
        }

        from config.loader import deep_merge

        return deep_merge(defaults, backend_config)

    def get_config_section(self, section: str) -> Dict[str, Any]:
        """Get configuration section with fallback defaults"""
        return self.get_nested(section, {})

    def get_redis_config(self) -> Dict[str, Any]:
        """Get Redis configuration from SSOT config (single source of truth).

        Issue #12748: CANONICAL core Redis connection config. Reached via
        ConfigManager (config_manager) and config.get_redis_config() (config/__init__.py,
        pure delegate). config.__init__._ConfigStub.get_redis_config() mirrors
        this shape for the circular-import re-entry path only.

        NOT the same concern as services.config_service.ConfigService.
        get_redis_config() (task-transport-scoped redis sub-config, distinct
        db index db_tasks vs db_main here) — that is a different scope/owner
        sharing only the function name, intentionally left unconverged.
        """
        from autobot_shared.redis_management.database_names import database_number
        from autobot_shared.ssot_config import config as ssot

        return {
            "enabled": ssot.redis.enabled,
            "host": ssot.vm.redis,
            "port": ssot.port.redis,
            "password": ssot.redis.password,
            "username": ssot.redis.username,
            "db": database_number("main"),  # #19232: the one name -> number table
        }

    def get_ollama_url(self) -> str:
        """Get the Ollama service URL from configuration (backward compatibility)"""
        # First check environment variable
        env_url = ssot_config.ollama_url
        if env_url:
            return env_url

        # Then check configuration
        endpoint = self.get_nested("backend.llm.local.providers.ollama.endpoint")
        if endpoint:
            return ollama_base_url(endpoint)

        host = self.get_nested("backend.llm.local.providers.ollama.host")
        if host:
            return host

        # Finally fall back to configured host (Issue #63 consolidation)
        ollama_host = self.get_host("ollama")
        ollama_port = self.get_port("ollama")
        if ollama_host and ollama_port:
            return ollama_base_url(f"http://{ollama_host}:{ollama_port}")
        return ollama_base_url(f"http://{NetworkConstants.LOCALHOST_NAME}:{NetworkConstants.OLLAMA_PORT}")

    def get_ollama_url_for_model(self, model_name: str) -> str:
        """Get Ollama URL routed by model name (#1070).

        Delegates to ModelConfigMixin.get_ollama_endpoint_for_model
        which checks gpu_endpoint/gpu_models in config.yaml.
        Falls back to get_ollama_url() if GPU routing is not
        configured or the model is not a GPU model.
        """
        return self.get_ollama_endpoint_for_model(model_name)

    def get_redis_url(self) -> str:
        """The Redis URL without credentials (backward compatibility).

        #19232: the one endpoint resolver builds it; the ``memory.redis`` fallback
        here was a second builder, and unreachable once ``redis_url`` always answers.
        """
        return ssot_config.redis_url

    def get_distributed_services_config(self) -> Dict[str, Any]:
        """Get distributed services configuration from NetworkConstants"""
        return {
            "frontend": {
                "host": str(NetworkConstants.FRONTEND_VM_IP),
                "port": NetworkConstants.FRONTEND_PORT,
            },
            "npu_worker": {
                "host": str(NetworkConstants.NPU_WORKER_VM_IP),
                "port": NetworkConstants.NPU_WORKER_PORT,
            },
            "redis": {
                "host": str(NetworkConstants.REDIS_VM_IP),
                "port": NetworkConstants.REDIS_PORT,
            },
            "ai_stack": {
                "host": str(NetworkConstants.AI_STACK_VM_IP),
                "port": NetworkConstants.AI_STACK_PORT,
            },
            "browser": {
                "host": str(NetworkConstants.BROWSER_VM_IP),
                "port": NetworkConstants.BROWSER_SERVICE_PORT,
            },
        }

    def get_cors_origins(self) -> list:
        """Generate CORS origins from ALL infrastructure machines (#815).

        Precedence:
          1. ``security.cors_origins`` in the config file (explicit override).
          2. ``CORS_ORIGINS`` env — comma-separated; rendered by the backend
             Ansible role (roles/backend/templates/backend.env.j2) and the
             single source of truth for a deployed fleet (#11805).
          3. Generated per-host defaults from ``NetworkConstants`` so that
             adding a new machine automatically allows CORS from it.

        #11805: the env var was rendered by every deploy but never read here,
        so real deployments fell through to the generated defaults. Those are
        ``http://{ip}:{port}`` only — a TLS browser origin (``https://<host>``,
        no port) could never match, and api/ws_security.py rejected EVERY
        WebSocket handshake with 403 (live events, voice streaming).
        """
        explicit_origins = self.get_nested("security.cors_origins", [])
        if explicit_origins:
            return explicit_origins

        env_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
        if env_origins:
            return env_origins

        origins: set[str] = set()

        # Localhost variants for development
        dev_ports = {
            NetworkConstants.FRONTEND_PORT,
            NetworkConstants.BACKEND_PORT,
            NetworkConstants.BROWSER_SERVICE_PORT,
        }
        for port in dev_ports:
            origins.add(f"http://{NetworkConstants.LOCALHOST_NAME}:{port}")
            origins.add(f"http://{NetworkConstants.LOCALHOST_IP}:{port}")

        # Every AutoBot VM with its primary service port
        for host in NetworkConstants.get_host_configs():
            origins.add(f"http://{host['ip']}:{host['port']}")

        return sorted(origins)

    def get_path(self, category: str, name: str = None) -> str:
        """
        Get filesystem path from configuration.

        Provides compatibility with config_helper.cfg.get_path()
        for config consolidation (Issue #63).

        Args:
            category: Path category (e.g., 'logs', 'data', 'config')
            name: Optional specific path name within category

        Returns:
            Filesystem path string
        """
        if name:
            path = self.get_nested(f"paths.{category}.{name}")
        else:
            path = self.get_nested(f"paths.{category}")

        if path:
            return str(path)

        # Fallback defaults using centralized PathConstants (Issue #380)
        defaults = {
            "logs": str(PATH.LOGS_DIR),
            "data": str(PATH.DATA_DIR),
            "config": str(PATH.CONFIG_DIR),
            "reports": str(PATH.REPORTS_DIR),
        }
        return defaults.get(category, str(PATH.PROJECT_ROOT))

    def get_api_key(self, provider: str) -> str:
        """Get API key for a cloud LLM provider (#536).

        Priority: env AUTOBOT_{PROVIDER}_API_KEY > config > empty string.
        """
        env_val = os.getenv(
            f"AUTOBOT_{provider.upper()}_API_KEY"
        )  # ssot-config-exempt: dynamic provider API key lookup
        if env_val:
            return env_val
        return self.get_nested(f"backend.llm.cloud.providers.{provider}.api_key", "")

    def get_active_provider(self) -> str:
        """Get the currently active LLM provider (#536).

        Priority: env AUTOBOT_LLM_PROVIDER > config > 'ollama'.
        """
        env_provider = ssot_config.llm_provider
        if env_provider:
            return env_provider
        return self.get_nested("backend.llm.active_provider", "ollama")
