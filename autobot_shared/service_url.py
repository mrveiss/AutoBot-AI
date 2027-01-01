# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place the ``http(s)://host:port`` URL of one of our services is written (#22153).

A leaf module with no imports, so the SSOT config, the deployment profile and the standalone
scripts can all use it. The scheme comes from the caller's TLS flag and is never guessed from
the port. Where ``ssot_config`` has a URL property (``config.backend_url``, ...), use that.
"""

from __future__ import annotations


def url_host(host: str) -> str:
    """*host* as a URL authority writes it: an IPv6 literal in brackets, anything else unchanged."""
    text = str(host)
    return f"[{text}]" if ":" in text and not text.startswith("[") else text


def service_url(host: str, port: int | str, *, tls: bool = False, path: str = "") -> str:
    """``http://host:port`` (``https`` when *tls*), followed by *path* when one is given.

    No slash is added after the port unless *path* carries one or lacks its leading one.
    """
    scheme = "https" if tls else "http"
    if path and not path.startswith("/"):
        path = f"/{path}"
    return f"{scheme}://{url_host(host)}:{port}{path}"
