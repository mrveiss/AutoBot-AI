# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Service Registry
=======================

Provides service discovery and configuration management for distributed deployments.
Supports multiple deployment patterns: single-machine, Docker Compose, and distributed.

Key Features:
- Environment-based service discovery
- Health checking with circuit breakers
- Fallback strategies for service failures
- Support for external service registries (Consul, etcd)
- Automatic service URL construction
- Configuration-driven service mapping

Usage:
    registry = ServiceRegistry()
    redis_url = registry.get_service_url("redis")
    ai_endpoint = registry.get_service_url("ai-stack", "/api/process")
"""

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List
from urllib.parse import urlsplit

import aiohttp
import yaml

from autobot_shared.config_file_loading import load_config_file
from autobot_shared.deployment_profile import FrontendServedByError, frontend_url
from autobot_shared.http_client import get_http_client
from autobot_shared.network_constants import NetworkConstants
from autobot_shared.service_registry_core import (
    SERVICE_DEFINITIONS,
    DeploymentMode,
    ServiceHealth,
    build_base_url,
    join_service_path,
    resolve_deployment_mode,
)

# Import unified configuration system - NO HARDCODED VALUES
from config.manager import get_config_manager

config = get_config_manager()
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.ssot_constants import CircuitBreakerDefaults, RetryConfig
from autobot_shared.status_enums import HealthStatus
from autobot_shared.tls import get_internal_tls_context
from constants.api_constants import PATH_HEALTH

# Alias of the canonical enum (#12771): same members, same identity.
RegistryServiceStatus = HealthStatus


@dataclass
class ServiceConfig:
    """Service configuration with health checking"""

    name: str
    host: str
    port: int
    scheme: str = "http"
    path: str = ""
    health_endpoint: str = PATH_HEALTH
    timeout: int = None  # Will use config
    retries: int = None  # Will use config
    circuit_breaker_threshold: int = None  # Will use config
    circuit_breaker_timeout: int = None  # Will use config
    unknown_url: str = ""  # why this service has no known address; it is then not probed (#23691)


class ServiceRegistry:
    """
    Centralized service discovery and configuration management.

    Handles multiple deployment scenarios:
    1. Local development (localhost)
    2. Docker Compose (container names)
    3. Distributed deployment (external hosts)
    4. Cloud deployment (managed services)
    """

    # Issue #380: Cache service configs to avoid repeated dict creation/config lookups
    _cached_default_services: Dict | None = None
    _cached_host_patterns: Dict | None = None

    # Service configurations from unified config - NO HARDCODED VALUES
    @classmethod
    def get_default_services(cls):
        """Get service configurations from unified config (cached)"""
        if cls._cached_default_services is not None:
            return cls._cached_default_services
        cls._cached_default_services = {
            name: {
                "port": d.port,
                "health_endpoint": d.health_path,
                "schemes": {"local": d.scheme, "docker": d.scheme, "distributed": d.scheme},
            }
            for name, d in SERVICE_DEFINITIONS.items()
        }
        return cls._cached_default_services

    # Host resolution patterns from unified config - NO HARDCODED VALUES
    @classmethod
    def get_host_patterns(cls):
        """The configured host of every service, and Docker Compose's container names (cached).

        A mode without container names of its own reads the configured hosts (#23766).
        """
        if cls._cached_host_patterns is not None:
            return cls._cached_host_patterns
        configured = {name: d.host for name, d in SERVICE_DEFINITIONS.items()}
        cls._cached_host_patterns = {
            **{mode: configured for mode in DeploymentMode},
            DeploymentMode.DOCKER_LOCAL: {
                "default": "autobot-{service}",
                "redis": "autobot-redis",
                "ai-stack": "autobot-ai-stack",
                "npu-worker": "autobot-npu-worker",
            },
        }
        return cls._cached_host_patterns

    def __init__(self, config_file: str | None = None):
        """Initialize service registry with optional configuration file"""
        self.logger = get_logger(__name__)
        self.services: Dict[str, ServiceConfig] = {}
        self.health_status: Dict[str, ServiceHealth] = {}
        self.deployment_mode = self._detect_deployment_mode()
        # Empty unless the installation names one: a made-up domain hid the configured hosts (#23766).
        self.domain = config.get_nested("deployment.domain") or ""

        # Load configuration from unified config
        self._load_default_services()
        self._point_frontend_at_its_served_url()
        if config_file:
            self._load_config_file(config_file)
        self._load_environment_config()
        self._pin_redis_to_endpoint()
        for service in self.services.values():
            self._complete(service)

        self.logger.info(f"Service registry initialized in {self.deployment_mode.value} mode")

    def _detect_deployment_mode(self) -> DeploymentMode:
        """The shared resolver (#19372): the flat ``config.get("deployment.mode")`` never found the key."""
        return resolve_deployment_mode(
            self.logger,
            kubernetes=bool(config.get_nested("deployment.kubernetes.service_host", False)),
            distributed=bool(config.get_nested("deployment.distributed", False)),
        )

    def _load_default_services(self):
        """Load default service configurations from unified config"""
        for service_name, svc_def in self.get_default_services().items():
            host = self._resolve_host(service_name)

            service_config = ServiceConfig(
                name=service_name,
                host=host,
                port=svc_def["port"],
                health_endpoint=svc_def["health_endpoint"],
                scheme=svc_def["schemes"].get(self.deployment_mode.value.split("_")[0], "http"),
            )

            self.services[service_name] = service_config

    def _complete(self, service: ServiceConfig) -> None:
        """Give *service* a health record, and the configured limits it does not set itself.

        A service named only in a config file had neither, so its check raised.
        """
        if service.timeout is None:
            service.timeout = config.get_timeout("service_registry", "default")
        if service.retries is None:
            service.retries = config.get_nested("service_registry.retries", RetryConfig.DEFAULT_RETRIES)
        if service.circuit_breaker_threshold is None:
            configured = config.get_nested("circuit_breaker.service_registry.failure_threshold")
            service.circuit_breaker_threshold = int(configured or CircuitBreakerDefaults.DEFAULT_FAILURE_THRESHOLD)
        if service.circuit_breaker_timeout is None:
            service.circuit_breaker_timeout = config.get_timeout("circuit_breaker", "recovery")
        self.health_status[service.name] = ServiceHealth(status=RegistryServiceStatus.UNKNOWN, last_check=0)

    def _resolve_host(self, service_name: str) -> str:
        """The host of *service_name*: its name under the configured domain, else its configured host.

        The domain applies in distributed mode and only when ``deployment.domain`` is configured. A host
        configured for one service wins over both: ``_load_environment_config`` applies it.
        """
        if self.domain and self.deployment_mode == DeploymentMode.DISTRIBUTED:
            return f"{service_name}.{self.domain}"

        patterns = self.get_host_patterns()[self.deployment_mode]
        pattern = patterns[service_name] if service_name in patterns else patterns["default"]
        return pattern.format(service=service_name)

    def _load_config_file(self, config_file: str):
        """Load services from configuration file"""
        try:
            parser = yaml.safe_load if config_file.endswith((".yaml", ".yml")) else json.load
            loaded = load_config_file(config_file, dict, "Service registry", parser=parser).values
            deployment = loaded.get("deployment") or {}
            infrastructure = loaded.get("infrastructure") or {}
            default_host = (infrastructure.get("defaults") or {}).get("localhost", NetworkConstants.LOCALHOST_IP)
            default_port = (infrastructure.get("ports") or {}).get("default", 80)

            services_config = loaded.get("services", {})
            for service_name, service_data in services_config.items():
                if service_name in self.services:
                    # Update existing service
                    service = self.services[service_name]
                    service.host = service_data.get("host", service.host)
                    service.port = service_data.get("port", service.port)
                    service.scheme = service_data.get("scheme", service.scheme)
                    service.health_endpoint = service_data.get("health_endpoint", service.health_endpoint)
                else:
                    # Add new service
                    self.services[service_name] = ServiceConfig(
                        name=service_name,
                        host=service_data.get("host", default_host),
                        port=service_data.get("port", default_port),
                        scheme=service_data.get("scheme", deployment.get("default_scheme", "http")),
                        health_endpoint=service_data.get(
                            "health_endpoint", deployment.get("default_health_endpoint", PATH_HEALTH)
                        ),
                    )

        except Exception as e:
            self.logger.error("Failed to load config file %s: %s", config_file, e)

    def _load_environment_config(self):
        """Load service configurations from environment variables"""
        for service_name in self.services:
            service = self.services[service_name]

            # Update from environment variables
            # Load service-specific overrides from config
            service_key = service_name.replace("-", "_")

            # CRITICAL: Respect LOCAL mode patterns for localhost services
            # Don't override Ollama/LMStudio hosts in LOCAL mode
            if self.deployment_mode == DeploymentMode.LOCAL and service_name in (
                "ollama",
                "lmstudio",
            ):
                # Keep the LOCAL mode host pattern, don't override with explicit config
                pass
            else:
                service.host = config.get_nested(f"services.{service_key}.host") or service.host
            service.port = int(config.get_nested(f"services.{service_key}.port") or service.port)
            service.scheme = config.get_nested(f"services.{service_key}.scheme") or service.scheme
            service.path = config.get_nested(f"services.{service_key}.path") or service.path
            service.health_endpoint = (
                config.get_nested(f"services.{service_key}.health_endpoint") or service.health_endpoint
            )

    def _point_frontend_at_its_served_url(self) -> None:
        """Scheme and port of the frontend from the served-URL resolver: its SSOT port is Vite's (#23691).

        Runs before the config file and the environment, so an address configured for the service still wins.
        While what serves the frontend is unknown it has no address to check, configured or not.
        """
        service = self.services.get("frontend")
        if service is None:
            return
        try:
            served = urlsplit(frontend_url(ssot_config, service.host))
        except FrontendServedByError as exc:
            service.unknown_url = str(exc)
            return
        service.scheme, service.port = served.scheme, served.port

    def _pin_redis_to_endpoint(self) -> None:
        """Report Redis where the canonical client dials it (#19232).

        Redis has ONE resolution path, ``endpoint.resolve_redis_endpoint``; the
        deployment-mode patterns and config overrides above would be a second.
        """
        from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

        redis_service = self.services.get("redis")
        if redis_service is None:
            return
        resolved = resolve_redis_endpoint()
        redis_service.host, redis_service.port = resolved.host, resolved.port
        redis_service.scheme = "rediss" if resolved.tls else "redis"

    def get_service_url(self, service_name: str, path: str = "") -> str:
        """
        Get full URL for a service

        Args:
            service_name: Name of the service
            path: Optional path to append

        Returns:
            Full service URL

        Raises:
            ValueError: the service is not registered. A miss never falls back
                to a default host (#18639); the SSOT lookup
                ``autobot_shared.ssot_config`` ``get_service_url`` returns None
                instead. Neither guesses an endpoint.

        Example:
            registry.get_service_url("redis")
            registry.get_service_url("ai-stack", "/api/process")
        """
        if service_name not in self.services:
            self.logger.error("Unknown service: %s", service_name)
            raise ValueError(f"Service '{service_name}' not found in registry")

        service = self.services[service_name]

        base_url = build_base_url(service.scheme, service.host, service.port)
        return join_service_path(base_url, service.path, path)

    def get_service_config(self, service_name: str) -> ServiceConfig | None:
        """Get service configuration"""
        return self.services.get(service_name)

    def list_services(self) -> List[str]:
        """List all registered services"""
        return list(self.services.keys())

    def register_service(self, service_config: ServiceConfig):
        """Register a new service"""
        self.services[service_config.name] = service_config
        self._complete(service_config)
        self.logger.info("Registered service: %s", service_config.name)

    async def check_service_health(self, service_name: str) -> ServiceHealth:
        """Check one service now, unless its breaker is open or it cannot be checked, and record what came of it."""
        if service_name not in self.services:
            raise ValueError(f"Service '{service_name}' not found")

        service = self.services[service_name]
        health = self.health_status[service_name]
        started = time.time()

        if health.circuit_open_until > started:
            health.status = RegistryServiceStatus.CIRCUIT_OPEN  # only for a check that was skipped (#23691)
            return health

        health.response_time = None
        probe = self._probe_for(service)
        if probe is None:
            health.status = RegistryServiceStatus.UNKNOWN
            health.error = service.unknown_url or f"no health check for this {service.scheme}:// service"
            return health

        health.error = await self._failure_of(probe, service)
        if health.error is None:
            health.response_time = time.time() - started
        self._record_outcome(service, health, started)
        return health

    async def _failure_of(self, probe, service: ServiceConfig) -> str | None:
        """Run *probe*: None when *service* passed, else the reason, logged once."""
        try:
            reason = await asyncio.wait_for(probe(service), timeout=service.timeout)
        except Exception as e:
            self.logger.warning("Health check failed for %s: %s: %s", service.name, type(e).__name__, e)
            return type(e).__name__  # not its text, which can hold an address: the record is shown to users
        if reason:
            self.logger.warning("Health check failed for %s: %s", service.name, reason)
        return reason

    def _probe_for(self, service: ServiceConfig):
        """The check that speaks the protocol of *service*, or None when there is none (#19075)."""
        if service.unknown_url:
            return None
        if service.scheme in ("http", "https"):
            return self._probe_http
        return self._probe_redis if self._is_the_redis(service) else None

    @staticmethod
    def _is_the_redis(service: ServiceConfig) -> bool:
        """Whether *service* is the Redis the canonical client dials; its answer says nothing about another one."""
        from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

        if service.scheme not in ("redis", "rediss"):
            return False
        resolved = resolve_redis_endpoint()
        return (service.host, service.port, service.scheme == "rediss") == (resolved.host, resolved.port, resolved.tls)

    async def _probe_http(self, service: ServiceConfig) -> str | None:
        """None when the health URL answers 200, else what it answered."""
        url = self.get_service_url(service.name, service.health_endpoint)
        options: Dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=service.timeout)}
        if service.scheme == "https":
            options["ssl"] = get_internal_tls_context(url, ssot_config.misc.tls_ca_path)
        async with get_http_client().tracked_request("GET", url, suppress_error_log=True, **options) as response:
            return None if response.status == 200 else f"HTTP {response.status}"

    async def _probe_redis(self, _service: ServiceConfig) -> str | None:
        """None when Redis answers a PING through the canonical client."""
        from autobot_shared.redis_client import get_redis_client  # it reads the config that builds this registry

        client = await get_redis_client(async_client=True, database="main")
        if client is None:
            return "no connection"
        return None if await client.ping() else "no answer to PING"

    def _record_outcome(self, service: ServiceConfig, health: ServiceHealth, checked_at: float) -> None:
        """Store the result of a check that ran, and open the breaker once enough of them failed in a row."""
        health.last_check = checked_at
        if health.error is None:
            health.status = RegistryServiceStatus.HEALTHY
            health.failure_count = 0
            return
        health.status = RegistryServiceStatus.UNHEALTHY
        health.failure_count += 1
        if health.failure_count >= service.circuit_breaker_threshold:
            health.circuit_open_until = checked_at + service.circuit_breaker_timeout
        if health.failure_count == service.circuit_breaker_threshold:
            self.logger.error("Circuit breaker opened for %s", service.name)

    async def check_all_services_health(self) -> Dict[str, ServiceHealth]:
        """Check health of all registered services"""
        tasks = []
        for service_name in self.services:
            task = self.check_service_health(service_name)
            tasks.append(task)

        results = await asyncio.gather(*tasks, return_exceptions=True)

        health_report = {}
        for i, service_name in enumerate(self.services):
            if isinstance(results[i], Exception):
                self.logger.error("Health check error for %s: %s", service_name, results[i])
                health_report[service_name] = ServiceHealth(
                    status=RegistryServiceStatus.UNHEALTHY, last_check=time.time(), error=type(results[i]).__name__
                )
            else:
                health_report[service_name] = results[i]

        return health_report

    def get_service_health(self, service_name: str) -> ServiceHealth:
        """Get cached health status for a service"""
        return self.health_status.get(service_name, ServiceHealth(status=RegistryServiceStatus.UNKNOWN, last_check=0))

    def is_service_healthy(self, service_name: str, max_age: int = 60) -> bool:
        """Check if service is healthy (with cache age limit)"""
        health = self.get_service_health(service_name)

        # Check if health data is too old
        if time.time() - health.last_check > max_age:
            return False

        return health.status == RegistryServiceStatus.HEALTHY

    def get_deployment_info(self) -> Dict[str, Any]:
        """Get deployment information"""
        return {
            "deployment_mode": self.deployment_mode.value,
            "domain": self.domain,
            "services_count": len(self.services),
            "services": {
                name: {
                    "url": None if self.services[name].unknown_url else self.get_service_url(name),
                    "health": self.get_service_health(name).status.value,
                }
                for name in self.services
            },
        }


# Global service registry instance (thread-safe)
import threading

_registry: ServiceRegistry | None = None
_registry_lock = threading.Lock()


def get_service_registry(config_file: str | None = None) -> ServiceRegistry:
    """Get global service registry instance (singleton, thread-safe)"""
    global _registry
    if _registry is None:
        with _registry_lock:
            # Double-check after acquiring lock
            if _registry is None:
                _registry = ServiceRegistry(config_file)
    return _registry


def get_service_url(service_name: str, path: str = "") -> str:
    """Convenience function to get service URL"""
    registry = get_service_registry()
    return registry.get_service_url(service_name, path)


# Legacy compatibility functions
def get_ai_stack_url(path: str = "") -> str:
    """Get AI stack URL"""
    return get_service_url("ai-stack", path)


def get_npu_worker_url(path: str = "") -> str:
    """Get NPU worker URL"""
    return get_service_url("npu-worker", path)
