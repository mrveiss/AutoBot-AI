# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared utilities for testing connections to various services.
Eliminates duplication across system.py, llm.py, and redis.py
"""

import asyncio
import time
from datetime import datetime, timezone

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.ollama_urls import ollama_generate_url, ollama_tags_url
from autobot_shared.redis_client import get_redis_client
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.ssot_config import get_ollama_url

# NOTE: must be `config_manager` (config/manager.py's ConfigManager, backed by
# config.yaml + defaults.py), not `config` (the SSOT AutoBotConfig proxy from
# autobot_shared/ssot_config.py, attribute-access only). The `.get()`/
# `.get_nested()` lookups below require `config_manager`. Using `config` here
# previously raised AttributeError (#12069, same root cause as #11971).
from config import config_manager
from constants.model_constants import ModelConstants
from type_defs.common import Metadata

logger = get_logger(__name__)

# Cache for health status with 30-second TTL
_health_cache = {"data": None, "timestamp": 0, "ttl": 30}

# Lock for thread-safe access to _health_cache
_health_cache_lock = asyncio.Lock()


class ConnectionTester:
    """Centralized connection testing for all backend services"""

    @staticmethod
    async def get_fast_health_status() -> Metadata:
        """Fast health check without expensive operations (< 1 second)"""
        try:
            # Check cache first (thread-safe)
            current_time = time.time()
            async with _health_cache_lock:
                if _health_cache["data"] and current_time - _health_cache["timestamp"] < _health_cache["ttl"]:
                    return _health_cache["data"]

            # Quick Redis check
            redis_client = get_redis_client()
            redis_status = "disconnected"
            try:
                if redis_client:
                    # Issue #361 - avoid blocking
                    await asyncio.to_thread(redis_client.ping)
                    redis_status = "connected"
            except Exception as e:
                logger.debug("Redis health check failed: %s", e)

            # Quick Ollama availability check (no generation test)
            ollama_status = "disconnected"
            try:
                ollama_endpoint = get_ollama_url()
                ollama_check_url = ollama_tags_url(ollama_endpoint)
                timeout = aiohttp.ClientTimeout(total=_ssot_config.timeout.health_check)
                # Issue #12979: shared pool instead of a per-probe session.
                # suppress_error_log because this probe already swallows failure
                # into a "disconnected" status and logs it at DEBUG below.
                async with get_http_client().tracked_request(
                    "GET",
                    ollama_check_url,
                    timeout=timeout,
                    suppress_error_log=True,
                ) as response:
                    if response.status == 200:
                        ollama_status = "connected"
            except Exception as e:
                logger.debug("Ollama health check failed: %s", e)

            health_data = {
                "status": "healthy",
                "backend": "connected",
                "ollama": ollama_status,
                "redis_status": redis_status,
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                "fast_check": True,
            }

            # Cache the result (thread-safe)
            async with _health_cache_lock:
                _health_cache["data"] = health_data
                _health_cache["timestamp"] = current_time

            return health_data

        except Exception as e:
            logger.error("Error in fast health check: %s", str(e))
            return {
                "status": "unhealthy",
                "backend": "connected",
                "ollama": "unknown",
                "redis_status": "unknown",
                "error": "Internal server error",
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                "fast_check": True,
            }

    @staticmethod
    def _is_search_module(module) -> bool:
        """Check if a module entry represents the RediSearch module."""
        if isinstance(module, dict):
            return module.get("name") == "search" or module.get(b"name") == b"search"
        if hasattr(module, "__getitem__"):
            return module.get("name") == "search" or module.get(b"name") == b"search"
        return False

    @staticmethod
    def _check_redis_search_module(redis_client) -> bool:
        """Check if RediSearch module is loaded in Redis."""
        try:
            modules = redis_client.module_list()
            if not modules or not isinstance(modules, list):
                return False
            return any(ConnectionTester._is_search_module(module) for module in modules)
        except Exception:
            # If we can't check modules, assume it's not loaded
            return False

    @staticmethod
    def _get_ollama_config_from_new_structure() -> tuple:
        """Get Ollama config from new structure (Issue #336 - extracted helper)."""
        endpoint = None
        model = None
        llm_config = config_manager.get("backend", {}).get("llm", {})
        is_local_ollama = (
            llm_config.get("provider_type") == "local" and llm_config.get("local", {}).get("provider") == "ollama"
        )
        if is_local_ollama:
            ollama_providers = llm_config.get("local", {}).get("providers", {})
            ollama_config = ollama_providers.get("ollama", {})
            endpoint = ollama_config.get("endpoint")
            model = ollama_config.get("selected_model")
        return endpoint, model

    @staticmethod
    def _get_ollama_config_fallback(endpoint: str, model: str) -> tuple:
        """Get Ollama config from legacy/env (Issue #336 - extracted helper)."""
        if not endpoint:
            endpoint = config_manager.get_nested(
                "backend.ollama_endpoint",
                ollama_generate_url(get_ollama_url()),
            )
        if not model:
            model = config_manager.get_nested(
                "backend.ollama_model",
                _ssot_config.llm.default_model or ModelConstants.DEFAULT_OLLAMA_MODEL,
            )
        # Final fallbacks
        if not endpoint:
            endpoint = ollama_generate_url(get_ollama_url())
        if not model:
            model = _ssot_config.llm.default_model or ModelConstants.DEFAULT_OLLAMA_MODEL
        return endpoint, model

    @staticmethod
    async def _test_ollama_model(endpoint: str, model: str) -> Metadata:
        """Test Ollama model generation (Issue #336 - extracted helper)."""
        test_payload = {
            "model": model,
            "prompt": "Test connection - respond with 'OK'",
            "stream": False,
        }
        gen_timeout = aiohttp.ClientTimeout(total=_ssot_config.timeout.llm)
        # Issue #12979: shared pool. Status is inspected rather than raised on,
        # so this keeps the explicit response block instead of post_json().
        async with get_http_client().tracked_request(
            "POST",
            ollama_generate_url(endpoint),
            json=test_payload,
            timeout=gen_timeout,
        ) as resp:
            if resp.status == 200:
                result = await resp.json()
                response_text = result.get("response", "No response text")
                test_response = (
                    response_text[:100] + "..."
                    if response_text and response_text != "No response text"
                    else "No response"
                )
                return {
                    "status": "connected",
                    "message": f"Successfully connected to Ollama with model '{model}'",
                    "endpoint": endpoint,
                    "model": model,
                    "current_model": model,
                    "test_response": test_response,
                }
            error_text = await resp.text()
            return {
                "status": "partial",
                "message": f"Connected to Ollama but model '{model}' failed to respond",
                "endpoint": endpoint,
                "model": model,
                "current_model": model,
                "error": error_text,
            }

    @staticmethod
    async def test_ollama_connection() -> Metadata:
        """Test Ollama LLM connection with current configuration"""
        try:
            endpoint, model = ConnectionTester._get_ollama_config_from_new_structure()
            endpoint, model = ConnectionTester._get_ollama_config_fallback(endpoint, model)

            check_url = ollama_tags_url(endpoint)
            timeout = aiohttp.ClientTimeout(total=_ssot_config.timeout.http)

            # Issue #12979: shared pool. The reachability probe releases its
            # connection before the generation test runs, so the two requests
            # do not hold two pooled slots at once.
            async with get_http_client().tracked_request("GET", check_url, timeout=timeout) as response:
                if response.status != 200:
                    return {
                        "status": "disconnected",
                        "message": f"Failed to connect to Ollama at {check_url}",
                        "endpoint": endpoint,
                        "status_code": response.status,
                    }

            return await ConnectionTester._test_ollama_model(endpoint, model)

        except Exception as e:
            logger.error("Ollama connection test failed: %s", str(e))
            return {
                "status": "disconnected",
                "message": "Failed to test Ollama connection",
            }

    @staticmethod
    def _get_redis_config_values() -> tuple:
        """
        Load Redis host and port from configuration.

        Issue #665: Extracted from test_redis_connection to reduce function length.

        Returns:
            Tuple of (redis_host, redis_port, error_response or None)
        """
        # Check task_transport config (backwards compatibility)
        task_transport_config = config_manager.get("task_transport", {})

        if task_transport_config.get("type") == "redis":
            redis_config = task_transport_config.get("redis", {})
            host = redis_config.get("host", _ssot_config.vm.redis)
            port = redis_config.get("port", _ssot_config.port.redis)
            return host, port, None

        # Check memory.redis config (current structure)
        memory_config = config_manager.get("memory", {})
        redis_config = memory_config.get("redis", {})

        if not redis_config.get("enabled", False):
            return (
                None,
                None,
                {
                    "status": "not_configured",
                    "message": "Redis is not enabled in memory configuration",
                },
            )

        host = redis_config.get("host", _ssot_config.vm.redis)
        port = redis_config.get("port", _ssot_config.port.redis)
        return host, port, None

    @staticmethod
    def test_redis_connection() -> Metadata:
        """
        Test Redis connection with current configuration.

        Issue #665: Refactored to use _get_redis_config_values helper.
        """
        try:
            # Issue #665: Use helper for config loading
            redis_host, redis_port, error = ConnectionTester._get_redis_config_values()
            if error:
                return error

            if not redis_host or not redis_port:
                return {
                    "status": "not_configured",
                    "message": "Redis configuration is incomplete (missing host or port)",
                }

            redis_client = get_redis_client()
            if redis_client is None:
                return {
                    "status": "not_configured",
                    "message": "Redis client could not be initialized",
                }
            redis_client.ping()

            # Check if RediSearch module is loaded
            redis_search_module_loaded = ConnectionTester._check_redis_search_module(redis_client)

            return {
                "status": "connected",
                "message": (f"Successfully connected to Redis at {redis_host}:{redis_port}"),
                "host": redis_host,
                "port": redis_port,
                "redis_search_module_loaded": redis_search_module_loaded,
            }
        except Exception as e:
            logger.error("Redis connection test failed: %s", str(e))
            return {
                "status": "disconnected",
                "message": "Failed to connect to Redis",
            }

    @staticmethod
    async def _check_ollama_embedding(provider_config: dict, current_model: str, provider: str) -> Metadata:
        """Check Ollama embedding model availability (reduces nesting in _get_embedding_status)."""
        ollama_host = provider_config.get("host", get_ollama_url())
        tags_url = ollama_tags_url(ollama_host)
        timeout = aiohttp.ClientTimeout(total=_ssot_config.timeout.connect)

        # Issue #12979: shared pool; status is inspected, so the response block stays.
        async with get_http_client().tracked_request("GET", tags_url, timeout=timeout) as response:
            if response.status != 200:
                return {
                    "connected": False,
                    "current_model": current_model,
                    "provider": provider,
                    "message": f"Cannot connect to Ollama at {ollama_host}",
                }
            data = await response.json()
            available_models = [model["name"] for model in data.get("models", [])]
            model_available = current_model in available_models if current_model else False
            return {
                "connected": True,
                "current_model": current_model,
                "model_available": model_available,
                "provider": provider,
                "message": (f"Embedding model '{current_model}' " f"{'available' if model_available else 'not found'}"),
            }

    @staticmethod
    async def _get_embedding_status() -> Metadata:
        """Get current embedding model status"""
        try:
            # Get embedding configuration from unified config
            llm_config = config_manager.get_llm_config()
            embedding_config = llm_config.get("unified", {}).get("embedding", {})

            if not embedding_config:
                return {
                    "connected": False,
                    "current_model": None,
                    "message": "No embedding configuration found",
                }

            provider = embedding_config.get("provider", _ssot_config.llm.llamaindex_embedding_provider)
            provider_config = embedding_config.get("providers", {}).get(provider, {})
            current_model = provider_config.get("selected_model")

            if provider == "ollama":
                return await ConnectionTester._check_ollama_embedding(provider_config, current_model, provider)

            if provider == "openai":
                # For OpenAI, just return configured status
                return {
                    "connected": True,  # Assume connected if API key is configured
                    "current_model": current_model,
                    "provider": provider,
                    "message": f"OpenAI embedding model '{current_model}' configured",
                }

            else:
                return {
                    "connected": False,
                    "current_model": current_model,
                    "provider": provider,
                    "message": f"Unknown embedding provider: {provider}",
                }

        except Exception as e:
            logger.error("Error getting embedding status: %s", str(e))
            return {
                "connected": False,
                "current_model": None,
                "message": "Error checking embedding status",
            }

    @staticmethod
    async def get_comprehensive_health_status() -> Metadata:
        """Get comprehensive health status for all services"""
        try:
            # Test Ollama
            ollama_status = await ConnectionTester.test_ollama_connection()
            ollama_healthy = ollama_status["status"] == "connected"

            # Test Redis
            redis_result = ConnectionTester.test_redis_connection()

            # Get current embedding model status
            embedding_status = await ConnectionTester._get_embedding_status()

            return {
                "status": "healthy",
                "backend": "connected",
                "ollama": "connected" if ollama_healthy else "disconnected",
                "llm_status": ollama_healthy,
                "current_model": ollama_status.get("current_model"),
                "embedding_status": embedding_status.get("connected", False),
                "current_embedding_model": embedding_status.get("current_model"),
                "redis_status": redis_result["status"],
                "redis_search_module_loaded": redis_result.get("redis_search_module_loaded", False),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                "details": {
                    "ollama": ollama_status,
                    "redis": redis_result,
                    "embedding": embedding_status,
                },
            }
        except Exception as e:
            logger.error("Error in comprehensive health check: %s", str(e))
            return {
                "status": "unhealthy",
                "backend": "connected",
                "ollama": "unknown",
                "redis_status": "unknown",
                "redis_search_module_loaded": False,
                "error": "Internal server error",
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }


class ModelManager:
    """Centralized model management for LLM services"""

    # Rate limiting for warnings to prevent log spam
    _last_ollama_warning = 0
    _warning_interval = 60  # Only warn once per minute

    # Rate limiting for warnings to prevent log spam
    _last_ollama_warning = 0
    _warning_interval = 60  # Only warn once per minute

    @staticmethod
    async def get_available_models() -> Metadata:
        """Get list of available LLM models from all configured providers.

        ``ollama_reachable`` is False when the Ollama lookup failed, so a caller can tell that from an empty list.
        """
        models = []

        try:
            # Get Ollama models
            ollama_models = await ModelManager._fetch_ollama_models()
            models.extend(ollama_models or [])

            # Add configured models from config
            llm_config = config_manager.get("llm_config", {})
            ollama_config_models = llm_config.get("ollama", {}).get("models", {})
            for key, model_name in ollama_config_models.items():
                if not any(m["name"] == model_name for m in models):
                    models.append(
                        {
                            "name": model_name,
                            "type": "ollama",
                            "configured": True,
                            "available": False,
                        }
                    )

            return {
                "status": "success",
                "models": models,
                "total_count": len(models),
                "ollama_reachable": ollama_models is not None,
            }
        except Exception as e:
            logger.error("Error getting available models: %s", str(e))
            return {
                "status": "error",
                "error": "Internal server error",
                "models": [],
                "total_count": 0,
                "ollama_reachable": False,
            }

    @staticmethod
    def _parse_ollama_model(model: dict) -> dict:
        """Parse a single Ollama model entry into standardized format."""
        return {
            "name": model.get("name", "Unknown"),
            "type": "ollama",
            "size": model.get("size", 0),
            "modified_at": model.get("modified_at", ""),
            "available": True,
        }

    @staticmethod
    def _log_ollama_warning_if_needed(error: Exception) -> None:
        """Log Ollama warning with rate limiting to prevent spam."""
        current_time = time.time()
        time_since_last = current_time - ModelManager._last_ollama_warning
        if time_since_last >= ModelManager._warning_interval:
            logger.warning("Failed to get Ollama models: %s", str(error))
            ModelManager._last_ollama_warning = current_time

    @staticmethod
    async def _get_ollama_models() -> list:
        """Get models from Ollama service; [] when there are none or the lookup failed."""
        return await ModelManager._fetch_ollama_models() or []

    @staticmethod
    async def _fetch_ollama_models() -> list | None:
        """Get models from Ollama service; None when the lookup failed."""
        try:
            ollama_config = config_manager.get_nested("llm_config.ollama", {})
            ollama_host = ollama_config.get("host", get_ollama_url())
            ollama_url = ollama_tags_url(ollama_host)

            timeout = aiohttp.ClientTimeout(total=_ssot_config.timeout.http)
            # Issue #12979: shared pool. suppress_error_log because this path
            # already rate-limits its own failure warning below to avoid spam
            # when Ollama is not running.
            async with get_http_client().tracked_request(
                "GET",
                ollama_url,
                timeout=timeout,
                suppress_error_log=True,
            ) as response:
                if response.status != 200:
                    return None
                ollama_data = await response.json()
                raw_models = ollama_data.get("models", [])
                return [ModelManager._parse_ollama_model(model) for model in raw_models]
        except Exception as e:
            ModelManager._log_ollama_warning_if_needed(e)
            return None
