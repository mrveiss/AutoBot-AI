# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Required fields and VNC ports of a /secrets ``infrastructure_host`` entry (#22145, #24495).

A host must say who to log in as and what it offers. Neither has a default: a
guessed ``root`` / ``ssh`` made every incomplete entry look usable and sent
credentials to an account the user never named.

A host has two VNC ports. ``vnc_port`` is the raw VNC (RFB) port the Desktop controls connect to;
``novnc_port`` is the web (noVNC) port the viewer loads, and when it is unset the configured desktop web
port applies. Both are refused outside the TCP port range when a host is written.
"""

from typing import Any, Dict, List

from fastapi import HTTPException

from autobot_shared.ssot_checked_values import PORT_RANGE

HOST_REQUIRED_FIELDS = ("username", "capabilities")

HOST_FIELDS_CODE = "host_fields_missing"  # stable code; the UI maps it to its own text

HOST_FIELDS_MESSAGE = "Infrastructure host is missing required field(s): {fields}. Set them in Secrets."

HOST_PORT_FIELDS = ("vnc_port", "novnc_port")

HOST_PORT_CODE = "host_port_invalid"


def missing_host_fields(meta: Dict[str, Any] | None) -> List[str]:
    """Names of the required host fields that are absent or empty in *meta*."""
    meta = meta or {}
    return [name for name in HOST_REQUIRED_FIELDS if not meta.get(name)]


def host_fields_detail(missing: List[str]) -> Dict[str, Any]:
    """The 422 body for an incomplete host: a stable code, an English message and the field names."""
    return {
        "code": HOST_FIELDS_CODE,
        "message": HOST_FIELDS_MESSAGE.format(fields=", ".join(missing)),
        "fields": missing,
    }


def _is_host(secret_type: Any) -> bool:
    return str(getattr(secret_type, "value", secret_type)) == "infrastructure_host"


def _is_port(value: Any) -> bool:
    """A whole number in the TCP port range, also when written as digits."""
    text = str(value)
    if not (text.isascii() and text.isdigit()) or len(text) > len(str(PORT_RANGE[1])):
        return False
    return PORT_RANGE[0] <= int(text) <= PORT_RANGE[1]


def refuse_bad_host_ports(secret_type: Any, meta: Dict[str, Any] | None) -> None:
    """Raise a 422 naming each VNC port of a host that is set and is not a port number."""
    if not _is_host(secret_type):
        return
    meta = meta or {}
    bad = [name for name in HOST_PORT_FIELDS if meta.get(name) not in (None, "") and not _is_port(meta[name])]
    if bad:
        message = f"Not a port from {PORT_RANGE[0]} to {PORT_RANGE[1]}: {', '.join(bad)}."
        raise HTTPException(status_code=422, detail={"code": HOST_PORT_CODE, "message": message, "fields": bad})


def refuse_incomplete_host(secret_type: Any, meta: Dict[str, Any] | None) -> None:
    """Raise a 422 when a new infrastructure host lacks a required field or has a bad VNC port."""
    if not _is_host(secret_type):
        return
    refuse_bad_host_ports(secret_type, meta)
    missing = missing_host_fields(meta)
    if missing:
        raise HTTPException(status_code=422, detail=host_fields_detail(missing))
