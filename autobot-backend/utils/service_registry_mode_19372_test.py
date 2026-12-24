# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#19372: the backend service registry honours AUTOBOT_DEPLOYMENT_MODE.

It used to ask the ConfigManager for the flat key ``"deployment.mode"``, which never exists, so
the variable never reached it and the registry always auto-detected.
"""

from __future__ import annotations

import logging
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from autobot_shared.service_registry_core import DeploymentMode
from utils import service_registry
from utils.service_registry import ServiceRegistry


def _detected(environ: dict) -> DeploymentMode:
    registry = ServiceRegistry.__new__(ServiceRegistry)  # only the mode decision is under test
    registry.logger = logging.getLogger(__name__)
    with patch.dict(os.environ, environ, clear=True), patch("os.path.exists", return_value=False):
        return registry._detect_deployment_mode()


def test_a_set_mode_wins() -> None:
    assert _detected({"AUTOBOT_DEPLOYMENT_MODE": "distributed"}) is DeploymentMode.DISTRIBUTED


def test_an_unset_mode_is_detected() -> None:
    assert _detected({}) is DeploymentMode.LOCAL


_SERVICES = {
    name: SimpleNamespace(name=name, host=host, port=port, scheme="http", health_path="/health")
    for name, host, port in (("ai-stack", "ai-host", 8080), ("backend", "backend-host", 8001))
}


def _registry(mode: DeploymentMode, configured: dict) -> ServiceRegistry:
    """A registry built in *mode*, over two services and a config that holds only *configured* paths."""
    with (
        patch.object(service_registry, "SERVICE_DEFINITIONS", _SERVICES),
        patch.object(service_registry, "config") as config,
        patch.object(ServiceRegistry, "_cached_default_services", None),
        patch.object(ServiceRegistry, "_cached_host_patterns", None),
        patch.object(ServiceRegistry, "_detect_deployment_mode", return_value=mode),
    ):
        config.get.side_effect = lambda key, default=None: default  # flat: a dotted key is never found
        config.get_nested.side_effect = lambda path, default=None: configured.get(path, default)
        config.get_timeout.return_value = 5
        return ServiceRegistry()


def _hosts(mode: DeploymentMode, configured: dict) -> dict:
    return {name: service.host for name, service in _registry(mode, configured).services.items()}


@pytest.mark.parametrize("mode", [mode for mode in DeploymentMode if mode is not DeploymentMode.DOCKER_LOCAL])
def test_a_mode_without_container_names_reads_the_configured_hosts(mode) -> None:
    """#23766: distributed mode answered ``ai-stack.autobot.local``; kubernetes and cloud had no pattern at all."""
    assert _hosts(mode, {}) == {"ai-stack": "ai-host", "backend": "backend-host"}


def test_docker_compose_keeps_its_container_names() -> None:
    assert _hosts(DeploymentMode.DOCKER_LOCAL, {}) == {"ai-stack": "autobot-ai-stack", "backend": "autobot-backend"}


def test_a_configured_domain_names_the_services_in_distributed_mode_only() -> None:
    domain = {"deployment.domain": "corp.example"}
    named = {"ai-stack": "ai-stack.corp.example", "backend": "backend.corp.example"}
    assert _hosts(DeploymentMode.DISTRIBUTED, domain) == named
    assert _hosts(DeploymentMode.LOCAL, domain) == {"ai-stack": "ai-host", "backend": "backend-host"}


def test_a_host_and_port_configured_for_one_service_win() -> None:
    configured = {
        "deployment.domain": "corp.example",
        "services.ai_stack.host": "special",
        "services.ai_stack.port": 9999,
    }
    service = _registry(DeploymentMode.DISTRIBUTED, configured).services["ai-stack"]
    assert (service.host, service.port) == ("special", 9999)
