# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request/response models for the field-seal re-key routes (``api/admin_field_reseal.py``, #20744).

No model here has a field that can carry a credential value: sites are described by name, store and location.
"""

from pydantic import BaseModel


class FieldSiteResponse(BaseModel):
    """One place a field-sealed value is stored. ``reseal_note`` is non-empty when this backend cannot re-seal it."""

    name: str
    store: str
    location: str
    resealable: bool
    reseal_note: str


class FieldSiteListResponse(BaseModel):
    """Every registered site, and whether the previous root key a re-seal needs is configured."""

    previous_root_key_configured: bool
    sites: list[FieldSiteResponse]


class FieldResealResponse(BaseModel):
    """The PENDING approval created; nothing has been re-sealed."""

    approval_id: str
    status: str
    action: str
    sites: list[str]
