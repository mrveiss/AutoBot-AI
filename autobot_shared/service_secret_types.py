# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Kinds of stored secret that only a service writes and reads (#24065).

They stand apart from ``status_enums.SecretType`` on purpose. That list is what a person can choose on the
secrets page and in ``POST /api/secrets``, and what an agent with the requirement "any" is offered. A kind
named here is neither: the service that creates the secret is the only one that may use it.

The values are stored in the ``type`` column of ``secrets``, so a value never changes.
"""

from __future__ import annotations

from enum import Enum


class ServiceSecretType(str, Enum):
    """One member for each kind of secret that belongs to a service."""

    ISSUE_CLAIMS_CLIENT = "issue_claims_client"  # nosec B105  # a kind of secret, not a secret
    PROVIDER_AUTH_TOKEN = "provider_auth_token"  # nosec B105  # a kind of secret, not a secret
