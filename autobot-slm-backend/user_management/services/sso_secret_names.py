# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The names an SSO provider's secrets carry in the SLM vault: one leaf module, imported by every user of them (#22630).

``sso_secrets``, ``sso_rotation`` and ``system_secrets_vault`` all need the type label, the entry name and the
field list; none of them may import another just to read a constant, so the three live here and import nothing
from the services.
"""

from __future__ import annotations

import uuid

# Vault secret type label stored with each SSO secret entry. A category label for the ``secret_type`` API field,
# NOT a credential: Bandit B105 fires only because the variable name contains "SECRET".
SSO_SECRET_TYPE = "sso-credential"  # nosec B105  # pragma: allowlist secret -- type label


# The provider config fields that hold a secret: the only fields a vault entry exists for.
SENSITIVE_FIELDS: list[str] = ["client_secret", "bind_password"]


def sso_vault_name(provider_id: uuid.UUID, field: str) -> str:
    """Canonical vault secret name of one provider field; it mirrors the legacy SystemSecret key."""
    return f"sso:provider:{provider_id}:{field}"
