# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC Company Pydantic schemas (GH#8211).

These schemas expose the Organization model via the LLC API.  The underlying
storage is the ``organizations`` table; the LLC layer adds company-lifecycle
semantics on top (sub-company hierarchy, budget, issue prefix, status).
"""

import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from autobot_shared.slug import url_slug
from llc.models.enums import LLCCompanyStatus


class CompanyBase(BaseModel):
    """Shared fields for company create/update/read."""

    name: str = Field(..., min_length=1, max_length=255)
    slug: str = Field(..., min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")
    description: Optional[str] = None
    issue_prefix: Optional[str] = Field(
        None,
        min_length=1,
        max_length=10,
        pattern=r"^[A-Z0-9]+$",
        description="Uppercase alphanumeric prefix for issue identifiers (e.g. MVA)",
    )
    budget_monthly_cents: int = Field(0, ge=0)
    brand_color: Optional[str] = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    require_approval_for_hires: bool = False
    require_approval_for_budget_raises: bool = False
    parent_org_id: Optional[uuid.UUID] = None

    model_config = {"from_attributes": True}


class CompanyCreate(CompanyBase):
    """Request body for POST /companies.

    ``slug`` is optional here (unlike CompanyBase): clients such as the creation
    wizard only collect a display name, so we derive a URL-safe slug from the
    name when one isn't supplied (GH#10715).
    """

    # Override the required base field: optional on create, derived if omitted.
    slug: Optional[str] = Field(None, max_length=100)
    llc_status: LLCCompanyStatus = LLCCompanyStatus.ONBOARDING

    @model_validator(mode="after")
    def _derive_slug(self) -> "CompanyCreate":
        # Normalise a provided slug, or derive one from the name, to guarantee
        # the CompanyBase contract (^[a-z0-9-]+$). Lowercase, collapse any run of
        # non-alphanumeric chars to a single hyphen, strip leading/trailing hyphens.
        source = (self.slug or "").strip() or self.name
        # #18093: `autobot_shared.slug.slugify` is this rule, shared with
        # `knowledge/adapters/okf_adapter` and `user_management/organization_service`.
        # The strip-after-truncate that only this site did is now the shared behaviour.
        slug = url_slug(source)  # 100 is slugify's default cap, which this site used
        if not slug:
            raise ValueError("Unable to derive a slug from the company name; provide a slug explicitly")
        self.slug = slug
        return self

    @field_validator("issue_prefix", mode="before")
    @classmethod
    def issue_prefix_uppercase(cls, v: Optional[str]) -> Optional[str]:
        # mode="before": uppercase the raw input so the ^[A-Z0-9]+$ pattern accepts
        # lowercase entries (normalise, don't reject).
        if isinstance(v, str):
            return v.upper()
        return v


class CompanyUpdate(BaseModel):
    """Request body for PATCH /companies/{id}.  All fields optional.

    ``llc_status`` is intentionally excluded — use the dedicated
    ``suspend()`` / ``archive()`` service methods so transition guards and
    audit trail are always applied.
    """

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    # parent_org_id is updatable (re-parenting) and cycle-guarded in update();
    # CompanyService.update() reads it, so it must stay on the schema (#10388).
    parent_org_id: Optional[uuid.UUID] = None
    issue_prefix: Optional[str] = Field(None, min_length=1, max_length=10, pattern=r"^[A-Z0-9]+$")
    budget_monthly_cents: Optional[int] = Field(None, ge=0)
    brand_color: Optional[str] = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    require_approval_for_hires: Optional[bool] = None
    require_approval_for_budget_raises: Optional[bool] = None
    pause_reason: Optional[str] = None

    model_config = {"from_attributes": True}


class CompanyRead(CompanyBase):
    """Response schema for a single company."""

    id: uuid.UUID
    llc_status: LLCCompanyStatus
    issue_counter: int
    spent_monthly_cents: int
    pause_reason: Optional[str] = None
    paused_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CompanyTimezoneWrite(BaseModel):
    """Request body for PUT /companies/{id}/timezone (#18432)."""

    timezone: str = Field(..., min_length=1, max_length=64)


class CompanyTimezoneRead(CompanyTimezoneWrite):
    """The company's default time zone, and whether the caller may change it."""

    can_edit: bool


class CompanyTreeNode(BaseModel):
    """Recursive node for GET /companies/{id}/tree."""

    id: uuid.UUID
    name: str
    slug: str
    llc_status: LLCCompanyStatus
    children: List["CompanyTreeNode"] = []

    model_config = {"from_attributes": True}


CompanyTreeNode.model_rebuild()


class CompanyAncestor(BaseModel):
    """Single entry in the ancestry chain for GET /companies/{id}/ancestry."""

    id: uuid.UUID
    name: str
    slug: str
    llc_status: LLCCompanyStatus

    model_config = {"from_attributes": True}


__all__ = [
    "CompanyBase",
    "CompanyCreate",
    "CompanyUpdate",
    "CompanyRead",
    "CompanyTimezoneRead",
    "CompanyTimezoneWrite",
    "CompanyTreeNode",
    "CompanyAncestor",
]
