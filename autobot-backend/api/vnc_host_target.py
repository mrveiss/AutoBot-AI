# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Resolve the host a chat Desktop control acts on (#22145).

The target comes ONLY from the user's /secrets ``infrastructure_host`` entries,
through the one lookup terminal_ssh also uses (``api.user_ssh_hosts``), which
takes the caller and their chat. A fleet node id, an unknown id or a host
without VNC is refused; there is no fallback to AutoBot's own display.
"""

import asyncio
import time
from dataclasses import dataclass

from fastapi import HTTPException

from api.infrastructure_host_rules import host_fields_detail, missing_host_fields
from api.user_ssh_hosts import HostViewer, host_of, vnc_password_of
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import TTL_10_SECONDS
from security.secrets_store_errors import SecretsStoreUnavailable
from services.slm_vnc_registry import (
    DesktopVmEndpoint,
    SlmRegistryUnavailable,
    desktop_vnc_endpoint,
    desktop_vnc_password,
)

logger = get_logger(__name__)

# Picker id of AutoBot's own desktop VM (owner 2026-11-24: the chat Desktop offers it next to the user's
# /secrets hosts). Distinct from any secret id; mirrored by DESKTOP_VM_HOST_ID in the frontend vnc-client.ts.
DESKTOP_VM_HOST_ID = "autobot-desktop-vm"

# Stable error code the UI maps to its own i18n text.
VNC_AUTH_MISSING = "vnc_credential_missing"
HOST_NOT_FOUND = "host_not_found"
HOST_VNC_UNAVAILABLE = "host_vnc_unavailable"
REGISTRY_UNAVAILABLE = "slm_registry_unavailable"
DESKTOP_VM_UNAVAILABLE = "desktop_vm_unavailable"
DESKTOP_MOVED = "desktop_moved"

# A node claim that does not match may force one registry read in this time, however many requests make it.
_forced_read_lock = asyncio.Lock()
_forced_read_at = float("-inf")
_forced_read_failed = False


@dataclass(frozen=True)
class VncTarget:
    host_id: str
    address: str
    port: int
    password: bytes


async def _vnc_password_for(viewer: HostViewer, host_id: str) -> bytes:
    """The host's VNC password, read off the event loop; fails closed with a stable error code when absent."""
    password = await asyncio.to_thread(vnc_password_of, viewer.user, host_id, viewer.chat_id)
    if password is None:
        raise HTTPException(
            status_code=422,
            detail={"code": VNC_AUTH_MISSING, "message": "No VNC password is stored for this host."},
        )
    return password


def _checked_host(viewer: HostViewer, host_id: str) -> dict:
    try:
        host = host_of(viewer.user, host_id, viewer.chat_id) if host_id else None
    except SecretsStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if host is None:
        raise HTTPException(
            status_code=404,
            detail={"code": HOST_NOT_FOUND, "message": "Host is not one of your /secrets infrastructure hosts"},
        )
    missing = missing_host_fields(host)
    if missing:
        raise HTTPException(status_code=422, detail=host_fields_detail(missing))
    if "vnc" not in host["capabilities"] or not host.get("vnc_port") or not host.get("host"):
        raise HTTPException(
            status_code=422,
            detail={"code": HOST_VNC_UNAVAILABLE, "message": "Host has no VNC capability or port in Secrets"},
        )
    return host


def resolve_host_id(viewer: HostViewer, host_id: str) -> str:
    """Validate that *host_id* is the desktop VM or a VNC-capable /secrets host; return it unchanged.

    Any other id (another fleet node, a stale or empty id) is refused with 404.
    """
    if host_id == DESKTOP_VM_HOST_ID:
        return host_id
    return _checked_host(viewer, host_id)["id"]


@dataclass(frozen=True)
class DesktopVm:
    """The resolved desktop VM: where the page, the proxy and the controls all go."""

    host: str
    web_port: int  # noVNC / websockify
    rfb_port: int  # raw VNC, for the controls
    endpoint: DesktopVmEndpoint


def _registry_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"code": REGISTRY_UNAVAILABLE, "message": "The SLM registry could not be read."},
    )


async def find_desktop_vm(*, force_refresh: bool = False) -> DesktopVm | None:
    """The desktop VM from the SLM's registered VNC desktop node, or None when none is registered.

    One solid VNC desktop (owner 2026-11-24): there is no main-machine fallback. No SLM link also means
    no registered node. An unreadable registry is a 503, not "none".
    """
    try:
        endpoint = await desktop_vnc_endpoint(force_refresh=force_refresh)
    except SlmRegistryUnavailable as exc:
        raise _registry_unavailable() from exc
    if endpoint is None:
        return None
    return DesktopVm(endpoint.host, endpoint.web_port, endpoint.rfb_port or config.port.vnc_server, endpoint)


async def resolve_desktop_vm() -> DesktopVm:
    """Like :func:`find_desktop_vm`, but a missing desktop VM is the stable 404 `desktop_vm_unavailable`."""
    vm = await find_desktop_vm()
    if vm is None:
        raise HTTPException(
            status_code=404,
            detail={"code": DESKTOP_VM_UNAVAILABLE, "message": "No VNC desktop is registered."},
        )
    return vm


async def desktop_vm_password(vm: DesktopVm) -> bytes:
    """The desktop VM node's own password, from the SLM registry; 422 `vnc_credential_missing` when it has none."""
    try:
        password = await desktop_vnc_password(vm.endpoint)
    except SlmRegistryUnavailable as exc:
        raise _registry_unavailable() from exc
    if not password:
        raise HTTPException(
            status_code=422,
            detail={"code": VNC_AUTH_MISSING, "message": "No VNC password is registered for the desktop VM."},
        )
    return password


async def _read_again() -> DesktopVm | None:
    """The desktop VM after a fresh registry read, or the cached one when a read was forced a moment ago.

    A read that failed is no answer: for the same time every mismatch gets its 503, without asking again.
    Held under a lock, so requests arriving during the read wait for its outcome instead of the older answer.
    """
    global _forced_read_at, _forced_read_failed
    async with _forced_read_lock:
        if time.monotonic() - _forced_read_at < TTL_10_SECONDS:
            if _forced_read_failed:
                raise _registry_unavailable()
            return await find_desktop_vm()
        try:
            vm = await find_desktop_vm(force_refresh=True)
            _forced_read_failed = False
            return vm
        except HTTPException:
            _forced_read_failed = True
            raise
        finally:
            _forced_read_at = time.monotonic()  # a failed read counts too: an outage is not hammered


async def _viewers_desktop_vm(claimed_node_id: str | None) -> DesktopVm:
    """The desktop VM, refused with 409 ``desktop_moved`` when it is no longer the node the viewer shows (#22311).

    A request with no claim (a page loaded before this change, a direct API caller) has no viewer to compare with
    and gets the current desktop VM. A mismatch reads the registry once more before refusing, because this
    worker's cached answer may be the older one (see :func:`_read_again` for how often).
    """
    if claimed_node_id is None:
        return await resolve_desktop_vm()
    vm = await find_desktop_vm()
    if vm is None or vm.endpoint.node_id != claimed_node_id:
        vm = await _read_again()
    if vm is None or vm.endpoint.node_id != claimed_node_id:
        raise HTTPException(
            status_code=409,
            detail={"code": DESKTOP_MOVED, "message": "The desktop moved to another node. Reconnect the viewer."},
        )
    return vm


async def require_viewers_desktop(viewer: HostViewer, host_id: str) -> None:
    """Validate *host_id* like :func:`resolve_host_id`, and refuse a desktop VM the viewer no longer shows."""
    resolve_host_id(viewer, host_id)
    if host_id == DESKTOP_VM_HOST_ID and viewer.node_id:
        await _viewers_desktop_vm(viewer.node_id)


async def _desktop_vm_target(claimed_node_id: str | None) -> VncTarget:
    vm = await _viewers_desktop_vm(claimed_node_id)
    return VncTarget(DESKTOP_VM_HOST_ID, vm.host, vm.rfb_port, await desktop_vm_password(vm))


async def resolve_vnc_target(viewer: HostViewer, host_id: str) -> VncTarget:
    """Address, RFB port and password of the selected desktop VM or /secrets host."""
    if host_id == DESKTOP_VM_HOST_ID:
        return await _desktop_vm_target(viewer.node_id)
    host = _checked_host(viewer, host_id)
    password = await _vnc_password_for(viewer, host["id"])
    return VncTarget(host["id"], host["host"], int(host["vnc_port"]), password)
