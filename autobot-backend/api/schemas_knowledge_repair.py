# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response of the fact projection repair (``api/knowledge_projection_repair.py``)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from api.schemas_knowledge import KnowledgeOrganizationCleanupResponse
from knowledge.schemas import CleanupOrphanedFactsResponse, DeduplicateFactsResponse


class ProjectionRepairRequest(BaseModel):
    """The number of facts without a Redis entry that the administrator confirms restoring."""

    confirm_restore: Optional[int] = Field(default=None, ge=0)
    #: ``awaiting_digest`` of the answer that gave the number.
    confirm_digest: Optional[str] = None


class ProjectionRepairResponse(BaseModel):
    """What a rebuild restored, and what it cannot restore from stored rows (#24338)."""

    status: Literal["success", "incomplete"]
    rebuilt: int
    failed: int
    counters: Literal["consistent", "corrected", "unchecked"]
    #: ``False`` when there was no vector store to ask: the vector counters were left as they are.
    vectors_checked: bool = True
    not_rebuilt: List[Literal["category_membership", "access_lists"]]
    #: Rows Redis holds no fact for, left alone until a request confirms this number.
    awaiting_confirmation: int = 0
    #: The digest of the waiting ids, which the confirming request repeats.
    awaiting_digest: Optional[str] = None


class RetentionCleanupResponse(KnowledgeOrganizationCleanupResponse):
    """``DELETE /cleanup``: also what waits for the confirmed number, and what was deleted incompletely."""

    incomplete: List[str] = []
    not_deleted: List[str] = []
    awaiting_confirmation: int = 0
    #: The digest of the waiting ids, which the confirming request repeats.
    awaiting_digest: Optional[str] = None


class DuplicateCleanupResponse(DeduplicateFactsResponse):
    """``POST /deduplicate``: also what waits for the confirmed set, and what did not go."""

    not_deleted: List[str] = []
    incomplete: List[str] = []
    awaiting_confirmation: int = 0
    #: The digest of the waiting ids, which the confirming request repeats.
    awaiting_digest: Optional[str] = None


class OrphanCleanupResponse(CleanupOrphanedFactsResponse):
    """``DELETE /orphans``: as :class:`DuplicateCleanupResponse`; ``reason`` says why a run was ``stopped``."""

    reason: Optional[str] = None
    not_deleted: List[str] = []
    incomplete: List[str] = []
    awaiting_confirmation: int = 0
    awaiting_digest: Optional[str] = None
