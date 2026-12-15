# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user backend's VNC password lookup for the shared RFB relay (#16299, #22144).

The handshake bridge, the byte streams and the forwarders moved to ``autobot_shared.vnc_relay`` so the
SLM backend runs the same code. What stays here is the one backend-specific part: where the password
comes from. ``api.vnc_proxy`` injects :func:`get_vnc_password` into ``relay_authenticated``.

Closes the VITE_*_VNC_PASSWORD leak: the backend answers the real server's password challenge itself,
using a password it reads from the canonical secrets system (never a local file -- a plaintext env-file
read would be a parallel credential path), and offers the browser security-type "None".
"""

from __future__ import annotations

from autobot_shared.vnc_rfb_auth import VncAuthError
from services.secrets_coordinator import SecretsCoordinator


async def get_vnc_password(vnc_type: str) -> bytes:
    """Read this vnc_type's password from the canonical secrets system.

    Fails closed: raises VncAuthError when no secret is registered, never
    falls back to an unauthenticated connection. #16299 review requirement:
    the password itself never appears in the raised message.
    """
    from api.envelope_secrets import get_coordinator  # noqa: PLC0415 -- avoid a router import cycle
    from autobot_shared.secrets_vault import VaultKind, VaultRef  # noqa: PLC0415
    from user_management.database import get_async_session_factory  # noqa: PLC0415

    vault = VaultRef(VaultKind.SYSTEM)
    coordinator: SecretsCoordinator = get_coordinator()
    secret_name = f"vnc-password-{vnc_type}"

    factory = get_async_session_factory()
    async with factory() as session:
        secrets = await coordinator.service_list(session, vault=vault)
        for secret in secrets:
            if secret.name == secret_name:
                return await coordinator.service_read(session, secret_id=secret.id, vault=vault)

    raise VncAuthError(f"no VNC password registered for vnc_type={vnc_type!r} in the secrets vault")
