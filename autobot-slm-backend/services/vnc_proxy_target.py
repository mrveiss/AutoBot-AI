# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the same-origin VNC proxy connects (#22144).

The proxy's upstream comes from the SLM's own ``NodeCredential`` and ``Node`` rows, keyed by the
``credential_id`` in the URL -- never from a host or port the request supplies, so the proxy is not an
open relay. This module is the one place that turns a ``credential_id`` into an address and a password,
and the one place that says how the SLM verifies the node's TLS for it.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.egress_allowlist import invalidate_internal_origin_cache, register_internal_origin_provider
from autobot_shared.env_registry_tls import DEFAULT_TLS_REMOTE_CERT_DIR
from autobot_shared.env_utils import env_str
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.tls import get_internal_tls_context
from autobot_shared.vnc_relay import VNC_UPSTREAM_SCHEME, websockify_url
from config import settings
from models.database import Node, NodeCredential
from services.database import db_service
from services.encryption import decrypt_data

logger = get_logger(__name__)


@dataclass(frozen=True)
class VncProxyTarget:
    """A resolved upstream: the node's address, its websockify port, and the credential's password."""

    host: str
    port: int
    password: bytes = field(repr=False)  # never in repr: it would reach logs and tracebacks

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"{VNC_UPSTREAM_SCHEME}://{host}:{self.port}"


def vnc_proxy_path(credential_id: str) -> str:
    """The same-origin path a browser opens for *credential_id*'s VNC session (served by ``api/vnc_proxy.py``).

    Relative to the page's own origin, so the strict CSP (``connect-src 'self'``) admits it and no node
    address ever reaches the browser. The reverse proxy maps ``<public_api_prefix>/ws/`` to this API.
    """
    return f"{settings.public_api_prefix.rstrip('/')}/ws/vnc/{credential_id}"


def upstream_ssl_context() -> ssl.SSLContext:
    """TLS policy for the node's ``--ssl-only`` websockify: verified, against the fleet's own CA.

    Nodes have their certificate from the fleet CA. An update puts that CA's certificate next to the node's own
    (``place_fleet_ca.yml``) and into no system trust store, so with the default context alone every node was
    refused and the desktop never showed. Without that file the shared context falls back to the system's
    store. ``SLM_VERIFY_SSL=false`` -- dev and test installs with self-signed certificates only (#2852) --
    turns verification off, exactly as the reconciler and blue/green health checks do for the same nodes.
    """
    cert_dir = env_str("AUTOBOT_TLS_REMOTE_CERT_DIR", DEFAULT_TLS_REMOTE_CERT_DIR) or DEFAULT_TLS_REMOTE_CERT_DIR
    ctx = get_internal_tls_context(ca_path=str(Path(cert_dir) / "ca-cert.pem"))
    if not settings.verify_ssl:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def resolve_vnc_proxy_target(db: AsyncSession, credential_id: str) -> VncProxyTarget | None:
    """The upstream for an active, websockify-enabled VNC credential, or ``None`` if there is none.

    ``None`` covers every refusal alike (unknown id, inactive, websockify off, node gone, password
    undecryptable) so a caller cannot tell a foreign id from a missing one.
    """
    result = await db.execute(
        select(NodeCredential, Node)
        .join(Node, NodeCredential.node_id == Node.node_id)
        .where(NodeCredential.credential_id == credential_id, NodeCredential.credential_type == "vnc")
    )
    row = result.first()
    if row is None:
        return None
    credential, node = row
    if not credential.is_active or credential.websockify_enabled is False or not credential.encrypted_password:
        return None
    try:
        password = decrypt_data(credential.encrypted_password).encode("utf-8")
    except Exception as exc:
        logger.error("Failed to decrypt the VNC password for credential %s: %s", credential_id, describe_failure(exc))
        return None
    return VncProxyTarget(host=node.ip_address, port=credential.port or settings.vnc_default_port, password=password)


async def _credential_origins() -> Iterable[str]:
    """Origins of every active websockify the SLM has a credential for (server-chosen, operator-registered).

    Egress policy admits an internal address only if it is on its allowlist; these rows are the SLM's own
    registry of its nodes, the same standing as the Docker proxy origin it already registers.
    """
    async with db_service.session() as db:
        result = await db.execute(
            select(NodeCredential.port, Node.ip_address)
            .join(Node, NodeCredential.node_id == Node.node_id)
            .where(NodeCredential.credential_type == "vnc", NodeCredential.is_active == True)  # noqa: E712
        )
        bases = [
            VncProxyTarget(host=ip, port=port or settings.vnc_default_port, password=b"").base_url
            for port, ip in result.all()
        ]
        return bases + [websockify_url(base) for base in bases]  # egress origins match on scheme: https and wss


register_internal_origin_provider(_credential_origins)


def forget_node_origins() -> None:
    """A node's address changed: drop the cached origins so the allowlist re-reads the new address."""
    invalidate_internal_origin_cache()
