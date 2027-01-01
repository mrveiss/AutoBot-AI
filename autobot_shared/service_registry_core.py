# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The overlapping core of the two ServiceRegistry implementations (#12771).

The backend registry (`autobot-backend/utils/service_registry.py`) and the deployment
scripts' registry (`autobot-infrastructure/shared/scripts/deployment_registry.py`) used
to mirror each other by comment, each with its own service table, URL builder and
health-state shape. This module is the one place those live; both are thin consumers.

What is here, and only this:

* ``SERVICE_DEFINITIONS`` -- service names, URL scheme and health path. Ports and hosts
  are NOT copied: each definition names the ``ssot_config`` attribute that owns them and
  reads it, so there is no second port table (``autobot_shared/ssot_config.py`` stays the
  single source).
* ``build_base_url`` / ``join_service_path`` -- the URL construction.
* ``ServiceHealth`` -- the health-state shape.
* ``DeploymentMode`` / ``parse_deployment_mode`` / ``detect_deployment_mode`` -- the
  deployment-mode vocabulary and the single detection decision; ``resolve_deployment_mode``
  is the one resolver every caller uses (#19316, #19372): ``AUTOBOT_DEPLOYMENT_MODE`` when
  set and valid, else detection.

What deliberately is NOT here: runtime discovery, circuit breaking and host patterns
(backend-only), and the urllib probe (scripts-only).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional

from autobot_shared import deployment_profile
from autobot_shared.service_url import url_host
from autobot_shared.ssot_config import config as ssot_config
from autobot_shared.ssot_constants import PATH_API_HEALTH, PATH_HEALTH, PATH_OLLAMA_TAGS

_ROOT_PATH = "/"


class DeploymentMode(Enum):
    """The valid modes: the registry's ``choices`` for ``AUTOBOT_DEPLOYMENT_MODE`` (#19187)."""

    LOCAL = "local"  # Single machine, no containers
    DOCKER_LOCAL = "docker_local"  # Docker Compose on single machine
    DISTRIBUTED = "distributed"  # Services across multiple machines
    KUBERNETES = "kubernetes"  # Kubernetes deployment


def parse_deployment_mode(raw: str, log: logging.Logger, source: str) -> Optional[DeploymentMode]:
    """Parse an explicit mode setting; warn and return None when it is not a mode."""
    if not raw:
        return None
    try:
        return DeploymentMode(raw.lower())
    except ValueError:
        log.warning("Invalid deployment mode from %s: %s", source, raw)
        return None


def detect_deployment_mode(
    explicit: Optional[DeploymentMode], in_container: bool, kubernetes: bool, distributed: bool
) -> DeploymentMode:
    """The one deployment-mode decision; callers only gather the signals (#12771).

    An explicit, valid mode wins. Otherwise the Kubernetes signal resolves to KUBERNETES
    with or without the Docker container marker (a pod under containerd has no ``/.dockerenv``,
    #19658); a container resolves to DISTRIBUTED, else DOCKER_LOCAL; a bare host is LOCAL.
    The deploy scripts have no cluster signals and pass ``kubernetes=False, distributed=False``.
    """
    if explicit:
        return explicit
    if kubernetes:
        return DeploymentMode.KUBERNETES
    if not in_container:
        return DeploymentMode.LOCAL
    return DeploymentMode.DISTRIBUTED if distributed else DeploymentMode.DOCKER_LOCAL


#: The marker file Docker creates in every container; its presence is the container signal.
_DOCKER_MARKER = "/.dockerenv"


def resolve_deployment_mode(
    log: Optional[logging.Logger] = None, *, kubernetes: bool = False, distributed: bool = False
) -> DeploymentMode:
    """The one deployment-mode resolver (#19316, #19372).

    The explicit mode is ``AUTOBOT_DEPLOYMENT_MODE`` read through ``deployment_profile`` (unset
    is ``""``: detect). An invalid value is warned about and detection decides.
    """
    raw = deployment_profile.deployment_mode()
    explicit = parse_deployment_mode(raw, log or logging.getLogger(__name__), deployment_profile.DEPLOYMENT_MODE_VAR)
    return detect_deployment_mode(
        explicit, in_container=os.path.exists(_DOCKER_MARKER), kubernetes=kubernetes, distributed=distributed
    )


@dataclass(frozen=True)
class ServiceEndpointSpec:
    """One registered service: static facts here, port and host read from ssot_config."""

    name: str
    port_attr: str  # attribute of ssot_config.port
    host_attr: str  # attribute of ssot_config.vm
    health_path: str
    scheme: str = "http"
    tls_port_attr: str = ""  # attribute of ssot_config.tls, for a service nginx/uvicorn serves over TLS (#22273)

    @property
    def port(self) -> int:
        """The SSOT port for this service."""
        return int(getattr(ssot_config.port, self.port_attr))

    @property
    def tls_port(self) -> int:
        """The SSOT TLS port; ``KeyError`` for a service that declares none, never a guess."""
        if not self.tls_port_attr:
            raise KeyError(f"service {self.name!r} declares no TLS port")
        return int(getattr(ssot_config.tls, self.tls_port_attr))

    @property
    def host(self) -> str:
        """The SSOT host for this service."""
        return str(getattr(ssot_config.vm, self.host_attr))

    def base_url(self) -> str:
        """`scheme://host:port` from SSOT; Redis's and the frontend's from their one resolver (#19232, #23691).

        The frontend's ``port`` is the Vite dev server's, so its URL is the served one; an unknown
        ``AUTOBOT_FRONTEND_SERVED_BY`` raises ``FrontendServedByError``.
        """
        if self.name == "redis":
            from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

            return resolve_redis_endpoint().url(with_auth=False)
        if self.name == "frontend":
            return deployment_profile.frontend_url(ssot_config)
        return build_base_url(self.scheme, self.host, self.port)


SERVICE_DEFINITIONS: Dict[str, ServiceEndpointSpec] = {
    d.name: d
    for d in (
        ServiceEndpointSpec("redis", "redis", "redis", _ROOT_PATH, scheme="redis"),
        ServiceEndpointSpec("ai-stack", "aistack", "aistack", PATH_HEALTH),
        ServiceEndpointSpec("npu-worker", "npu", "npu", PATH_HEALTH),
        ServiceEndpointSpec("backend", "backend", "main", PATH_API_HEALTH, tls_port_attr="backend_tls_port"),
        ServiceEndpointSpec("frontend", "frontend", "frontend", _ROOT_PATH, tls_port_attr="frontend_tls_port"),
        ServiceEndpointSpec("playwright-vnc", "browser", "browser", PATH_HEALTH),
        ServiceEndpointSpec("ollama", "ollama", "ollama", PATH_OLLAMA_TAGS),
    )
}


def service_base_urls() -> Dict[str, str]:
    """The base URL of every service; one whose URL cannot be known is left out, never guessed (#23691)."""
    urls: Dict[str, str] = {}
    for name, spec in SERVICE_DEFINITIONS.items():
        try:
            urls[name] = spec.base_url()
        except deployment_profile.FrontendServedByError as exc:
            logging.getLogger(__name__).warning("no URL for %s, it is left out: %s", name, exc)
    return urls


def shared_endpoint(name: str, *, health_path: bool = True, tls: bool = False) -> Dict[str, Any]:
    """Port (and health path) of a service, from the one definition (#22273).

    ``tls=True`` returns the TLS port (``backend_tls_port`` / ``frontend_tls_port``) as the
    port, for a consumer that probes the service over HTTPS.

    A consumer that adds its own facts (the SLM orchestrator: how to start, stop and probe a
    unit) spreads this into its entry instead of restating the port or the health path.
    """
    spec = SERVICE_DEFINITIONS[name]
    fields: Dict[str, Any] = {"default_port": spec.tls_port if tls else spec.port}
    if health_path:
        fields["health_check_path"] = spec.health_path
    return fields


def build_base_url(scheme: str, host: str, port: int) -> str:
    """Build `scheme://host:port`."""
    return f"{scheme}://{url_host(host)}:{port}"


def join_service_path(base_url: str, service_path: str = "", path: str = "") -> str:
    """Append the service's own path and a requested path to a base URL."""
    full_path = f"{service_path.rstrip('/')}{path}" if path else service_path
    if full_path and not full_path.startswith("/"):
        full_path = f"/{full_path}"
    return f"{base_url}{full_path}"


@dataclass
class ServiceHealth:
    """Service health state. `status` is a caller-owned enum (see each consumer)."""

    status: Any
    last_check: float
    failure_count: int = 0
    circuit_open_until: float = 0
    response_time: Optional[float] = None  # None: no answer, so no time either (#23691)
    error: Optional[str] = None  # why the last check failed, or why there was none
