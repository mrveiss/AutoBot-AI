# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An SDK client built for a run carries only what that run gave it (#22652)."""

from __future__ import annotations

from typing import Any, Mapping

from services.vault_bound_key import SCOPED_CREDENTIALS_KEY

#: What the OpenAI-style SDKs fill from the server's environment and send with every request.
_FROM_SERVER_ENVIRONMENT = ("organization", "project", "admin_api_key")


def without_server_extras(client: Any, settings: Mapping[str, Any]) -> Any:
    """*client*, without the headers and account names the SDK read from the server, when *settings* are a run's."""
    if settings.get(SCOPED_CREDENTIALS_KEY):
        client._custom_headers = {}  # the SDKs offer no option to leave the environment's extra headers out
        for name in _FROM_SERVER_ENVIRONMENT:
            if hasattr(client, name):
                setattr(client, name, None)
    return client
