# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Put a stored TLS certificate on its node (#23971)."""

import asyncio
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

_PLAYBOOK = "deploy-certificate.yml"
#: What the playbook's last task says; a quote or a line break ends it in Ansible's output.
_REASON = re.compile(r'NOT DEPLOYED: ([^"\\\r\n]+)')


def _write_pair(folder: Path, certs: dict[str, str]) -> dict[str, str]:
    """The stored certificate and key as files in *folder*, and the playbook variables that name them."""
    paths = {}
    for variable, stored in (("cert_file", "server_cert"), ("key_file", "server_key")):
        path = folder / f"{stored}.pem"
        path.write_text(certs[stored], encoding="utf-8")
        paths[variable] = str(path)
    return paths


async def deploy_certificate(
    target: str, certs: dict[str, str], execute_playbook: Callable[..., Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """Deploy *certs*, as ``TLSCredentialService.get_certificates`` returns them, to the node *target*.

    Returns ``{"success": bool, "message": str}``. The message gives the reason of a failure, for the
    person on the TLS page; the playbook's output goes no further than this function.
    """
    try:
        with tempfile.TemporaryDirectory() as folder:
            files = await asyncio.to_thread(_write_pair, Path(folder), certs)
            result = await execute_playbook(playbook_name=_PLAYBOOK, limit=[target], extra_vars=files)
    except Exception:
        logger.exception("Deploying a certificate to %s failed", target)
        return {"success": False, "message": "The certificate could not be deployed; the SLM log has the reason."}
    if result.get("success"):
        return {"success": True, "message": "Certificate deployed successfully"}
    said = _REASON.search(result.get("output") or "")
    reason = said.group(1).strip() if said else "the deployment run failed before it reached the certificate"
    logger.error("Certificate not deployed to %s: %s", target, reason)
    return {"success": False, "message": f"Not deployed: {reason}"}
