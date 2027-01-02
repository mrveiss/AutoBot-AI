# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Answers of the tag changes that touch many entries: rename, delete and merge (#24316)."""

from typing import List

from pydantic import BaseModel


class KnowledgeTagRenameResponse(BaseModel):
    """Response for PUT /tags/{tag_name}."""

    status: str
    old_tag: str
    new_tag: str
    affected_count: int
    message: str
    not_changed_count: int = 0


class KnowledgeTagDeleteResponse(BaseModel):
    """Response for DELETE /tags/{tag_name}."""

    status: str
    tag: str
    affected_count: int
    message: str
    not_changed_count: int = 0


class KnowledgeTagMergeResponse(BaseModel):
    """Response for POST /tags/merge."""

    status: str
    source_tags: List[str]
    target_tag: str
    affected_count: int
    message: str
    not_changed_count: int = 0
