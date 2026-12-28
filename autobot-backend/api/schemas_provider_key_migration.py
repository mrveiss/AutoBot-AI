# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models for the provider-key migration routes (``api/admin_provider_key_migration.py``, #22614).

No model here has a field that can carry a credential value: keys are described by name.
"""

from pydantic import BaseModel


class EnvKeysResponse(BaseModel):
    """Names of provider keys held in the environment and not yet in the vault. Never a value."""

    names: list[str]


class KeyMigrationResponse(BaseModel):
    """The PENDING approval created; nothing has been moved."""

    approval_id: str
    status: str
    action: str
    names: list[str]
