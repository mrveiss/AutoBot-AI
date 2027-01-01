# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one reader of the SSH and desktop hosts kept in the Secrets store (#19510).

Every lookup takes the authenticated caller and the chat the caller is in. A chat-scoped host resolves in
its own chat and in no other, and its VNC password is read in the host's own scope (#22312).
"""

from dataclasses import dataclass
from typing import Any, Dict, List

from fastapi import Depends, Request

from api.schemas_system import ChatSecretScope
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT
from autobot_shared.status_enums import SecretType
from security.secrets_store_errors import SecretsStoreUnavailable

logger = get_logger(__name__)

# Metadata key on the companion secret that holds a host's VNC password.
VNC_COMPANION_HOST_KEY = "vnc_host_id"


@dataclass(frozen=True)
class HostViewer:
    """Who is looking up a host: the authenticated user record, the chat they are in, and the desktop node they see.

    ``node_id`` is the caller's claim about the desktop VM node their viewer is connected to (#22311). It is only
    ever compared with the node the backend resolves itself; it never selects one.
    """

    user: Dict[str, Any] | None
    chat_id: str | None = None
    node_id: str | None = None


async def host_viewer(request: Request, current_user: Dict = Depends(get_current_user)) -> HostViewer:
    """Route dependency: the caller, and the ``chat_id`` and ``node_id`` query parameters.

    Read from the request so that no route's published parameters change. Chat-scoped secrets are an
    administrator's to read, so a chat named by anyone else is not taken.
    """
    is_admin = is_admin_role((current_user or {}).get("role"))
    chat_id = request.query_params.get("chat_id") if is_admin else None
    return HostViewer(current_user, chat_id or None, request.query_params.get("node_id") or None)


def _chat_of(entry: Dict[str, Any]) -> str | None:
    """The chat a stored entry belongs to, or None for one that is not chat-scoped."""
    return entry.get("chat_id") if entry.get("scope") == ChatSecretScope.CHAT else None


def _as_host(entry: Dict[str, Any]) -> Dict[str, Any]:
    meta = entry.get("metadata") or {}
    return {
        "id": entry["id"],
        "name": entry.get("name", ""),
        "host": meta.get("host", ""),
        "ssh_port": meta.get("ssh_port", DEFAULT_SSH_PORT),
        "vnc_port": meta.get("vnc_port") or None,  # raw VNC (RFB): the Desktop controls
        "novnc_port": meta.get("novnc_port") or None,  # noVNC web: the viewer; None = configured default
        "username": meta.get("username") or "",
        "os": meta.get("os"),
        "description": entry.get("description", ""),
        "capabilities": meta.get("capabilities") or [],
        "chat_id": _chat_of(entry),  # None for a general host: the page drops a chat's host when the chat changes
    }


def hosts_of(caller: Dict[str, Any] | None, chat_id: str | None = None) -> List[Dict[str, Any]]:
    """The hosts *caller* sees from the chat *chat_id*.

    Raises SecretsStoreUnavailable when the store is unreadable: that is not "no hosts" (#14126).
    """
    try:
        from api.secrets import secrets_manager

        return [
            _as_host(entry)
            for entry in secrets_manager.list_secrets(chat_id=chat_id)
            if entry.get("type") == SecretType.INFRASTRUCTURE_HOST.value
        ]
    except Exception as exc:
        logger.error("Failed to load infrastructure host secrets: %s", describe_failure(exc))
        raise SecretsStoreUnavailable("infrastructure host secrets") from exc


def host_of(caller: Dict[str, Any] | None, host_id: str, chat_id: str | None = None) -> Dict[str, Any] | None:
    """The host *host_id*, or None when it is not one *caller* sees from *chat_id* (a fleet node, a stale id)."""
    return next((host for host in hosts_of(caller, chat_id) if host["id"] == host_id), None)


def vnc_password_of(caller: Dict[str, Any] | None, host_id: str, chat_id: str | None = None) -> bytes | None:
    """Blocking: the stored VNC password of a host *caller* sees from *chat_id*, or None.

    It is a ``password`` secret linked by metadata, and it counts only in the host's own scope.
    """
    if host_of(caller, host_id, chat_id) is None:
        return None
    from api.secrets import secrets_manager

    entries = secrets_manager.list_secrets(chat_id=chat_id)
    host_chat = next((_chat_of(entry) for entry in entries if entry.get("id") == host_id), None)
    for entry in entries:
        if entry.get("type") != SecretType.PASSWORD.value or _chat_of(entry) != host_chat:
            continue
        if (entry.get("metadata") or {}).get(VNC_COMPANION_HOST_KEY) != host_id:
            continue
        secret = secrets_manager.get_secret(entry["id"], chat_id=host_chat)
        if secret and secret.get("value"):
            return str(secret["value"]).encode("utf-8")
    return None
