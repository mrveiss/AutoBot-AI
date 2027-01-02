#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Native VM Deployment Validation Script

Tests connectivity and health of all services across the deployment hosts:
- One or more target hosts/VMs (hypervisor-agnostic), at the addresses the shared settings give them
- The backend's host also runs the terminal and noVNC
All services run natively (no Docker containers).
"""

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit

import aiohttp
import redis
import repo_root_bootstrap  # noqa: F401 - puts the repo root on sys.path (#22566)

from autobot_shared.deployment_profile import try_frontend_url
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import PATH_OLLAMA_TAGS
from autobot_shared.tls import get_internal_tls_context

logger = logging.getLogger(__name__)

# The native deployment installs both on these ports; the shared settings have no entry for them.
_TERMINAL_PORT = 7681
_REDIS_INSIGHT_PORT = 8002


class ServiceStatus(Enum):
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNREACHABLE = "unreachable"


@dataclass
class ServiceCheck:
    name: str
    host: str
    port: int
    check_type: str
    endpoint: Optional[str] = None
    expected_response: Optional[str] = None
    timeout: int = 10
    scheme: str = "http"


def _web_check(name: str, url: str, endpoint: str, timeout: int | None = None) -> ServiceCheck:
    """A check of ``endpoint`` at a base URL from the settings, which also names the scheme."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname  # IPv6 keeps the brackets a URL needs
    extra = {"timeout": timeout} if timeout else {}
    return ServiceCheck(name, host, port, "http", parts.path.rstrip("/") + endpoint, scheme=parts.scheme, **extra)


def _build_service_definitions():
    """Build the list of services to validate (#1228)."""
    frontend_url = try_frontend_url(config)  # None, with a warning, when its served-by setting is invalid
    return [
        _web_check("Backend", config.backend_url, "/api/health"),
        ServiceCheck("Terminal", config.vm.main, _TERMINAL_PORT, "http", "/"),
        ServiceCheck("noVNC", config.vm.main, config.port.vnc, "http", "/"),
        *([_web_check("Frontend", frontend_url, "/")] if frontend_url else []),
        ServiceCheck("NPU Worker", config.vm.npu, config.port.npu, "http", "/health", None, 15),
        ServiceCheck("Redis Stack", config.vm.redis, config.port.redis, "redis", None, "PONG", 5),
        ServiceCheck("RedisInsight", config.vm.redis, _REDIS_INSIGHT_PORT, "http", "/"),
        ServiceCheck("AI Stack", config.vm.aistack, config.port.aistack, "http", "/health", None, 15),
        _web_check("Ollama", config.ollama_url, PATH_OLLAMA_TAGS, 20),  # the address clients dial (#18357)
        ServiceCheck("Browser Service", config.vm.browser, config.port.browser, "http", "/health"),  # #19324
    ]


class DeploymentValidator:
    def __init__(self):
        """Initialize deployment validator with service definitions."""
        self.services = _build_service_definitions()
        self.results: Dict[str, Dict] = {}

    async def check_http_service(self, service: ServiceCheck) -> Tuple[ServiceStatus, str]:
        """Check HTTP-based service health."""
        url = f"{service.scheme}://{service.host}:{service.port}{service.endpoint or ''}"

        try:
            # The deployment's own CA signs its certificates, so the system's trust store is not enough.
            tls = get_internal_tls_context(url, config.misc.tls_ca_path) if service.scheme == "https" else True
            timeout = aiohttp.ClientTimeout(total=service.timeout)
            # raw-session: one-shot validator, one call per service; a pool gains nothing
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, ssl=tls) as response:
                    if response.status == 200:
                        text = await response.text()
                        return (
                            ServiceStatus.HEALTHY,
                            f"HTTP {response.status} - {text[:100]}",
                        )
                    else:
                        return ServiceStatus.UNHEALTHY, f"HTTP {response.status}"
        except aiohttp.ClientError as e:
            return ServiceStatus.UNREACHABLE, f"Connection failed: {str(e)}"
        except asyncio.TimeoutError:
            return ServiceStatus.UNREACHABLE, f"Timeout after {service.timeout}s"
        except Exception as e:
            return ServiceStatus.UNREACHABLE, f"Unexpected error: {str(e)}"

    def check_redis_service(self, service: ServiceCheck) -> Tuple[ServiceStatus, str]:
        """Check Redis service health."""
        try:
            r = redis.Redis(
                host=service.host,
                port=service.port,
                password=os.environ.get(
                    "REDIS_PASSWORD",
                    os.environ.get("AUTOBOT_REDIS_PASSWORD", ""),
                ),
                username=os.environ.get("AUTOBOT_REDIS_USERNAME") or None,  # #16626
                socket_timeout=service.timeout,
                decode_responses=True,
            )

            response = r.ping()
            if response:
                info = r.info("server")
                version = info.get("redis_version", "unknown")
                return ServiceStatus.HEALTHY, f"Redis {version} - PONG received"
            else:
                return ServiceStatus.UNHEALTHY, "No PONG response"

        except redis.ConnectionError as e:
            return ServiceStatus.UNREACHABLE, f"Redis connection failed: {str(e)}"
        except redis.TimeoutError:
            return (
                ServiceStatus.UNREACHABLE,
                f"Redis timeout after {service.timeout}s",
            )
        except Exception as e:
            return ServiceStatus.UNREACHABLE, f"Redis error: {str(e)}"

    async def check_service(self, service: ServiceCheck) -> Dict:
        """Check individual service health."""
        logger.info("Checking %s at %s:%d...", service.name, service.host, service.port)

        start_time = time.time()

        if service.check_type == "http":
            status, message = await self.check_http_service(service)
        elif service.check_type == "redis":
            status, message = self.check_redis_service(service)
        else:
            status, message = ServiceStatus.UNREACHABLE, "Unknown check type"

        response_time = (time.time() - start_time) * 1000  # milliseconds

        result = {
            "name": service.name,
            "host": service.host,
            "port": service.port,
            "status": status.value,
            "message": message,
            "response_time_ms": round(response_time, 2),
            "timestamp": time.time(),
        }

        _log_service_result(service.name, status, message, response_time)

        return result

    async def validate_deployment(self) -> Dict:
        """Validate entire native deployment."""
        logger.info("AutoBot Native VM Deployment Validation")

        # Check all services concurrently
        tasks = [self.check_service(service) for service in self.services]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # Process results
        healthy, unhealthy, unreachable = self._tally_results(results)
        total = len(self.services)

        _log_summary(healthy, unhealthy, unreachable, total)
        overall_status = _determine_overall_status(healthy, total)

        return {
            "overall_status": overall_status,
            "healthy_count": healthy,
            "unhealthy_count": unhealthy,
            "unreachable_count": unreachable,
            "total_services": total,
            "results": self.results,
            "validation_timestamp": time.time(),
        }

    def _tally_results(self, results) -> Tuple[int, int, int]:
        """Count healthy/unhealthy/unreachable from gathered results."""
        healthy = unhealthy = unreachable = 0
        for result in results:
            if isinstance(result, Exception):
                logger.error("Service check failed: %s", result)
                continue
            self.results[result["name"]] = result
            if result["status"] == "healthy":
                healthy += 1
            elif result["status"] == "unhealthy":
                unhealthy += 1
            else:
                unreachable += 1
        return healthy, unhealthy, unreachable

    async def test_backend_vm_connectivity(self) -> Dict:
        """Test backend's ability to connect to VM services."""
        logger.info("Testing Backend -> VM Service Connectivity")

        connectivity_tests = []

        redis_result = _test_redis_connectivity()
        connectivity_tests.append(redis_result)

        http_services = [
            ("AI Stack", f"http://{config.vm.aistack}:{config.port.aistack}/health"),
            ("NPU Worker", f"http://{config.vm.npu}:{config.port.npu}/health"),
            # The address clients dial (#18357): a configured endpoint keeps its scheme and path.
            ("Ollama", f"{config.ollama_url}{PATH_OLLAMA_TAGS}"),
            ("Browser Service", f"http://{config.vm.browser}:{config.port.browser}/health"),  # #19324
        ]

        for name, url in http_services:
            connectivity_tests.append(await _test_http_connectivity(name, url))

        return {"connectivity_tests": connectivity_tests}

    def save_results(self, results: Dict, filename: str = None):
        """Save validation results to JSON file."""
        if filename is None:
            filename = f"/tmp/autobot-validation-{int(time.time())}.json"

        with open(filename, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, default=str)

        logger.info("Results saved to: %s", filename)


def _log_service_result(name: str, status: ServiceStatus, message: str, response_time: float):
    """Log a single service check result at appropriate level."""
    time_str = f"({response_time:.0f}ms)"
    if status == ServiceStatus.HEALTHY:
        logger.info("%s: %s %s", name, message, time_str)
    elif status == ServiceStatus.UNHEALTHY:
        logger.warning("%s: %s %s", name, message, time_str)
    else:
        logger.error("%s: %s %s", name, message, time_str)


def _log_summary(healthy: int, unhealthy: int, unreachable: int, total: int):
    """Log the validation summary counts."""
    logger.info("VALIDATION SUMMARY")
    logger.info("Healthy Services:     %d/%d", healthy, total)
    if unhealthy:
        logger.warning("Unhealthy Services:   %d/%d", unhealthy, total)
    if unreachable:
        logger.error("Unreachable Services: %d/%d", unreachable, total)


def _determine_overall_status(healthy: int, total: int) -> str:
    """Determine overall deployment status from health counts."""
    if healthy == total:
        logger.info("All services are healthy!")
        return "success"
    elif healthy >= total * 0.8:
        logger.warning("Some services need attention")
        return "warning"
    else:
        logger.error("Multiple services are down")
        return "failure"


def _test_redis_connectivity() -> Dict:
    """Test Redis connection from backend perspective (#1228)."""
    try:
        r = redis.Redis(
            host=config.vm.redis,
            port=config.port.redis,
            password=os.environ.get(
                "REDIS_PASSWORD",
                os.environ.get("AUTOBOT_REDIS_PASSWORD", ""),
            ),
            username=os.environ.get("AUTOBOT_REDIS_USERNAME") or None,  # #16626
            decode_responses=True,
        )
        r.ping()
        logger.info("Backend -> Redis: Connection successful")
        return {
            "test": "Backend -> Redis",
            "status": "success",
            "message": "Connection successful",
        }
    except Exception as e:
        logger.error("Backend -> Redis: %s", e)
        return {
            "test": "Backend -> Redis",
            "status": "failure",
            "message": str(e),
        }


async def _test_http_connectivity(name: str, url: str) -> Dict:
    """Test HTTP service connectivity from backend perspective (#1228)."""
    try:
        tls = get_internal_tls_context(url, config.misc.tls_ca_path) if url.startswith("https:") else True
        timeout = aiohttp.ClientTimeout(total=10)
        # raw-session: one-shot validator, one call per service; a pool gains nothing
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, ssl=tls) as response:
                if response.status == 200:
                    logger.info("Backend -> %s: HTTP %d", name, response.status)
                    return {
                        "test": f"Backend -> {name}",
                        "status": "success",
                        "message": f"HTTP {response.status}",
                    }
                else:
                    logger.error("Backend -> %s: HTTP %d", name, response.status)
                    return {
                        "test": f"Backend -> {name}",
                        "status": "failure",
                        "message": f"HTTP {response.status}",
                    }
    except Exception as e:
        logger.error("Backend -> %s: %s", name, e)
        return {
            "test": f"Backend -> {name}",
            "status": "failure",
            "message": str(e),
        }


async def main():
    """Entry point for native VM deployment validation."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    validator = DeploymentValidator()

    # Run validation
    validation_results = await validator.validate_deployment()
    connectivity_results = await validator.test_backend_vm_connectivity()

    # Combine results
    full_results = {**validation_results, **connectivity_results}

    # Save results
    validator.save_results(full_results)

    # Exit with appropriate code
    if validation_results["overall_status"] == "success":
        logger.info("Native deployment validation PASSED!")
        sys.exit(0)
    elif validation_results["overall_status"] == "warning":
        logger.warning("Native deployment validation completed with WARNINGS!")
        sys.exit(1)
    else:
        logger.error("Native deployment validation FAILED!")
        sys.exit(2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.warning("Validation interrupted by user")
        sys.exit(130)
    except Exception as e:
        logger.error("Validation failed with error: %s", e)
        sys.exit(1)
