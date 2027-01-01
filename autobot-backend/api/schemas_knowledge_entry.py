# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The request that adds an entry by hand, and who may read what it adds (#24012).

A visibility that needs a list of people, groups or an organisation is not offered, because the upload form
collects none of those yet. Used by ``api.schemas_knowledge``, which is where callers import the requests.
"""

from typing import List, Literal

from pydantic import BaseModel, Field, field_validator

from constants.threshold_constants import CategoryDefaults


class EntryAccessChoice(BaseModel):
    """The two access choices of the upload form."""

    access_level: Literal["user", "system", "general", "autobot"] = Field(
        default="user", description="Kind of knowledge; everyone may read 'general' and 'autobot'"
    )
    visibility: Literal["private", "system"] | None = Field(
        default=None, description="Who may read it; by default only its owner, or everyone if the access level says so"
    )


class AddFactsRequest(EntryAccessChoice):
    """Request model for adding text content to knowledge base."""

    content: str = Field(..., min_length=1, max_length=100000, description="Text content")
    title: str = Field(default="", max_length=500, description="Document title")
    source: str = Field(default="Manual Entry", max_length=500, description="Content source")
    category: str = Field(default=CategoryDefaults.GENERAL, max_length=100, description="Category")
    tags: List[str] = Field(default_factory=list, description="Tags for the content")
    board_id: str | None = Field(
        default=None, max_length=100, description="Board ID to scope this fact. None means global board."
    )

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v):
        if len(v) > 20:
            raise ValueError("Maximum 20 tags allowed")
        return [tag[:50] for tag in v]
