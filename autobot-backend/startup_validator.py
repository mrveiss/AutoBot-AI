# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Startup Dependency Validator

This module validates all critical dependencies and imports at startup to catch
issues early rather than masking them with lazy loading patterns.

Key Features:
- Comprehensive dependency validation
- Early failure detection
- Detailed error reporting
- Graceful fallback mechanisms
- Configuration validation
- Service connectivity testing

Usage:
    from startup_validator import validate_startup_dependencies
from autobot_shared.logging_manager import get_logger

    # In app startup
    validation_result = await validate_startup_dependencies()
    if not validation_result.success:
        logger.error("Startup validation failed: %s", validation_result.errors)
"""

import asyncio
import importlib
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.ollama_urls import ollama_tags_url
from autobot_shared.python_floor import declared_python_version, minimum_python_version
from autobot_shared.ssot_config import config as ssot_config
from config.manager import get_config_manager
from constants.path_constants import PATH

logger = get_logger(__name__)

config = get_config_manager()


def _minimum_python_version() -> Tuple[int, int]:
    """Interpreter floor read from `.python-version` (#13842, #20903) -- the same
    file CI, mypy, and both Dockerfiles read. Delegates to the shared module so
    the import-time refusal and this startup check share one implementation.
    A deployed host without the file runs on the swept fallback; say so, loudly.
    """
    floor = minimum_python_version()
    if declared_python_version() is None:
        logger.error(".python-version unreadable; running on the fallback Python floor %s.%s", *floor)
    return floor


@dataclass
class DependencyValidation:
    """Result of dependency validation"""

    success: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)

    def add_error(self, error: str, details: Any = None):
        """Add error to validation result and mark as failed."""
        self.errors.append(error)
        self.success = False
        if details:
            self.details[error] = details

    def add_warning(self, warning: str, details: Any = None):
        """Add warning to validation result without failing."""
        self.warnings.append(warning)
        if details:
            self.details[warning] = details


class StartupValidator:
    """Comprehensive startup dependency validator"""

    def __init__(self):
        """Initialize validator with default validation result and dependency lists."""
        self.result = DependencyValidation(success=True)

        # Critical imports that must be available. ``aioredis`` was listed here
        # until #13738; it has not been a dependency since the move to
        # ``redis.asyncio`` and would have reported a permanent false failure the
        # moment anything ran this validator.
        self.critical_imports = [
            "fastapi",
            "pydantic",
            "redis",
            "redis.asyncio",
            "jwt",
            "bcrypt",
            "yaml",
            "asyncio",
            "logging",
        ]

        # AutoBot modules that should be importable. These read ``src.*`` until
        # #13738 — a layout this repository has not used for a long time, so
        # every entry raised ModuleNotFoundError. Each name below is verified to
        # import under the backend's own sys.path.
        self.autobot_modules = [
            "autobot_shared.ssot_config",
            "auth_middleware",
            "security_layer",
            "knowledge_base_factory",
            "knowledge_base",
        ]

        # Optional modules (warnings only if missing).
        # Note: Obsolete chat_workflow_consolidated removed in Issue #567 archive cleanup.
        # ``conversation`` (deprecated in #3831) and ``llm_interface`` (gone) are
        # not listed: a warning for a module that was deliberately retired is
        # noise, not a signal.
        self.optional_modules = [
            "agents.kb_librarian_agent",
            "agents.librarian_assistant",
            "agents.llm_failsafe_agent",
            "async_chat_workflow",
            "autobot_shared.circuit_breaker",
        ]

        # Services to validate connectivity
        self.services = {
            "redis": self._validate_redis_connectivity,
            "ollama": self._validate_ollama_connectivity,
            "config": self._validate_configuration,
        }

    async def validate_all(self) -> DependencyValidation:
        """Run comprehensive validation"""
        logger.info("Starting comprehensive startup validation...")

        # Step 1: Validate critical Python imports
        self._validate_critical_imports()

        # Step 2: Validate AutoBot modules
        self._validate_autobot_modules()

        # Step 3: Validate optional modules (warnings only)
        self._validate_optional_modules()

        # Step 4: Validate configuration
        await self._validate_configuration()

        # Step 5: Validate service connectivity
        await self._validate_service_connectivity()

        # Step 5b: the pre-action verifier's model must be installed (#21844)
        await self._validate_verifier_model()

        # Step 6: Validate system requirements
        self._validate_system_requirements()

        # Report results
        if self.result.success:
            logger.info(f"✅ Startup validation completed successfully. {len(self.result.warnings)} warnings.")
        else:
            logger.error(
                "❌ Startup validation failed with %d errors and %d warnings.",
                len(self.result.errors),
                len(self.result.warnings),
            )

        for warning in self.result.warnings:
            logger.warning("⚠️  %s", warning)

        for error in self.result.errors:
            logger.error("❌ %s", error)

        return self.result

    def _validate_critical_imports(self):
        """Validate critical Python dependencies"""
        logger.info("Validating critical Python imports...")

        for module_name in self.critical_imports:
            try:
                importlib.import_module(module_name)
                logger.debug("✅ Critical import: %s", module_name)
            except ImportError as e:
                logger.error("Critical import failed: %s: %s", module_name, e)
                self.result.add_error(
                    f"Critical import failed: {module_name}",
                    {"error": type(e).__name__},
                )

    def _validate_autobot_modules(self):
        """Validate AutoBot-specific modules"""
        logger.info("Validating AutoBot modules...")

        for module_name in self.autobot_modules:
            try:
                importlib.import_module(module_name)
                logger.debug("✅ AutoBot module: %s", module_name)
            except ImportError as e:
                logger.error("AutoBot module import failed: %s: %s", module_name, e)
                self.result.add_error(
                    f"AutoBot module import failed: {module_name}",
                    {"error": type(e).__name__},
                )
            except Exception as e:
                # Module imported but failed to initialize
                logger.error("AutoBot module initialization failed: %s: %s", module_name, e)
                self.result.add_error(
                    f"AutoBot module initialization failed: {module_name}",
                    {"error": type(e).__name__},
                )

    def _validate_optional_modules(self):
        """Validate optional modules (warnings only)"""
        logger.info("Validating optional modules...")

        for module_name in self.optional_modules:
            try:
                importlib.import_module(module_name)
                logger.debug("✅ Optional module: %s", module_name)
            except ImportError as e:
                logger.debug("Optional module not available: %s: %s", module_name, e)
                self.result.add_warning(
                    f"Optional module not available: {module_name}",
                    {"error": type(e).__name__},
                )
            except Exception as e:
                logger.debug("Optional module initialization failed: %s: %s", module_name, e)
                self.result.add_warning(
                    f"Optional module initialization failed: {module_name}",
                    {"error": type(e).__name__},
                )

    async def _validate_configuration(self):
        """Validate configuration system"""
        logger.info("Validating configuration...")

        try:
            # Test basic config access
            backend_host = ssot_config.vm.main
            redis_host = ssot_config.vm.redis

            if not backend_host:
                self.result.add_error("Backend host not configured")

            if not redis_host:
                self.result.add_error("Redis host not configured")

            # Validate config structure
            config_validation = config.validate()
            if not config_validation["valid"]:
                for issue in config_validation["issues"]:
                    self.result.add_error(f"Configuration issue: {issue}")

            logger.debug("✅ Configuration validation passed")

        except Exception as e:
            logger.error("Configuration system failed: %s", e)
            self.result.add_error(
                "Configuration system failed",
                {"error": type(e).__name__},
            )

    async def _validate_service_connectivity(self):
        """Validate connectivity to external services"""
        logger.info("Validating service connectivity...")

        # Issue #370: Validate all services in parallel
        async def validate_single_service(service_name: str, validator_func):
            """Validate a single service and return result."""
            try:
                await validator_func()
                logger.debug("✅ Service connectivity: %s", service_name)
                return service_name, None
            except Exception as e:
                logger.error("Service connectivity check failed for %s: %s", service_name, e)
                return service_name, "Service connectivity check failed"

        results = await asyncio.gather(
            *[validate_single_service(name, func) for name, func in self.services.items()],
            return_exceptions=True,
        )

        for result in results:
            if isinstance(result, Exception):
                # Gather itself failed for some reason
                self.result.add_warning(f"Service validation error: {result}", {"error": str(result)})
            elif result[1] is not None:
                # Service connectivity issues are warnings, not errors
                # The system should still start but with reduced functionality
                service_name, error = result
                self.result.add_warning(f"Service connectivity failed: {service_name}", {"error": error})

    async def _validate_redis_connectivity(self):
        """Test Redis connectivity using canonical Redis utility"""
        try:
            if not ssot_config.redis.enabled:
                self.result.add_warning("Redis is disabled in configuration")
                return

            # Use canonical Redis utility instead of direct instantiation
            # This follows CLAUDE.md "🔴 REDIS CLIENT USAGE" policy
            from autobot_shared.redis_client import get_redis_client

            client = get_redis_client(database="main")
            if client is None:
                raise Exception("Redis client initialization returned None")

            # Test connection
            await asyncio.to_thread(client.ping)
            # Note: Connection pooling means we don't close individual clients
            # The redis_database_manager handles connection lifecycle

        except Exception as e:
            raise Exception(f"Redis connection test failed: {e}")

    async def _validate_ollama_connectivity(self):
        """Test Ollama service connectivity"""
        try:
            import aiohttp

            ollama_url = ssot_config.ollama_url
            health_url = ollama_tags_url(ollama_url)

            # Use singleton HTTP client for connection pooling
            http_client = get_http_client()
            async with await http_client.get(health_url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status != 200:
                    raise Exception(f"Ollama returned status {response.status}")

        except Exception as e:
            raise Exception(f"Ollama connectivity test failed: {e}")

    async def _validate_verifier_model(self):
        """Warn loudly when the configured verifier model is not installed (#21844); never an error."""
        try:
            from autobot_shared.verifier_model import check_verifier_model

            model, available = await check_verifier_model()
        except Exception as exc:  # noqa: BLE001 - an unreadable model list is not a startup failure
            logger.debug("verifier model check skipped: %s", exc)
            return
        if available is False:
            self.result.add_warning(
                f"Verifier model '{model}' is not installed; the pre-action verifier falls back to the provider "
                "default. Pull the model or change AUTOBOT_VERIFIER_MODEL."
            )

    def _validate_system_requirements(self):
        """Validate system-level requirements"""
        logger.info("Validating system requirements...")

        # Check Python version against the SSOT (#13842: `.python-version`, read
        # by `_minimum_python_version`). This is the only floor a running process
        # enforces, so it is the one a reader trusts — it previously read 3.12
        # while every other declaration said 3.14 (fixed in PR #13750) because
        # nothing tied it to the SSOT. The NPU worker's separate, older pin is
        # not relevant here; it runs its own venv and never imports this module.
        minimum_version = _minimum_python_version()
        if sys.version_info < minimum_version:
            self.result.add_error(f"Python {minimum_version[0]}.{minimum_version[1]}+ required, found {sys.version}")

        # Check disk space for logs and data
        try:
            import shutil

            # Use centralized PathConstants (Issue #380)
            _, _, free_space = shutil.disk_usage(PATH.PROJECT_ROOT)
            free_gb = free_space / (1024**3)

            if free_gb < 1:
                self.result.add_error(f"Insufficient disk space: {free_gb:.1f}GB available, minimum 1GB required")
            elif free_gb < 5:
                self.result.add_warning(f"Low disk space: {free_gb:.1f}GB available")

        except Exception as e:
            self.result.add_warning(f"Could not check disk space: {e}")

        logger.debug("✅ System requirements validation completed")


# Convenience functions
async def validate_startup_dependencies() -> DependencyValidation:
    """Main validation function"""
    validator = StartupValidator()
    return await validator.validate_all()


def validate_system_requirements() -> DependencyValidation:
    """Check the interpreter floor and free disk space (#13738).

    Split out of :meth:`StartupValidator.validate_all` so the boot path can gate
    on it alone. The rest of ``validate_all`` performs Redis and Ollama round
    trips, which belong in a health probe rather than in front of every start;
    this part is pure local inspection and costs nothing.

    The floor is load-bearing rather than advisory: ``autobot_shared/poll_loop_scheduler.py``
    calls ``asyncio.Task.cancelling()`` with no fallback, so on a sub-floor
    interpreter every LLC poll loop dies after one tick with an ``AttributeError``
    nothing ever retrieves (#13727). Failing loudly at boot is the difference
    between a clear error and background scheduling that silently does nothing.
    """
    validator = StartupValidator()
    validator._validate_system_requirements()
    return validator.result


def enforce_system_requirements() -> None:
    """Fail startup when the host cannot support the platform (#13738).

    Raises:
        RuntimeError: the interpreter is below the floor, or the disk is full.
            Warnings (low-but-sufficient disk) are logged and do not block boot.
    """
    from autobot_shared.placeholder_guard import enforce_no_placeholders

    enforce_no_placeholders()  # #20886: one clear error for an unfilled `YOUR_*` value, not one failure per client
    result = validate_system_requirements()
    for warning in result.warnings:
        logger.warning("Startup requirement warning: %s", warning)
    if result.success:
        return
    for error in result.errors:
        logger.error("Startup requirement not met: %s", error)
    raise RuntimeError("Startup requirements not met: " + "; ".join(result.errors))


def validate_import_quickly(module_name: str) -> Tuple[bool, str | None]:
    """Quick import validation for a single module"""
    try:
        importlib.import_module(module_name)
        return True, None
    except Exception as e:
        logger.error("Failed to import module %s: %s", module_name, e)
        return False, "Module import failed"


async def validate_service_health(service_name: str) -> Tuple[bool, str | None]:
    """Quick service health check"""
    validator = StartupValidator()

    if service_name in validator.services:
        try:
            await validator.services[service_name]()
            return True, None
        except Exception as e:
            logger.error("Service health check failed for %s: %s", service_name, e)
            return False, "Service health check failed"
    else:
        return False, f"Unknown service: {service_name}"


# Export key functions
__all__ = [
    "DependencyValidation",
    "StartupValidator",
    "enforce_system_requirements",
    "validate_system_requirements",
    "validate_startup_dependencies",
    "validate_import_quickly",
    "validate_service_health",
]
