# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
GroundedAgent data models - Tier 4 (Knowledge Grounding).

The claim, verification, conflict and response types that GroundedAgent
(services/grounded_agent.py) produces and the knowledge-grounding API returns.
Split out of the agent module so the orchestration and the data it passes
around can each be read, and sized, on their own (#14981).

Claim and VerifiedClaim (services/knowledge_grounding_models.py) and Conflict
(api/knowledge_grounding_models.py) are the one model each (#18086), shared with
the claim classifier, claim verifier and conflict resolver.
"""

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple
from uuid import uuid4

from api.knowledge_grounding_models import Conflict
from autobot_shared.status_enums import Severity
from services.knowledge_grounding_models import Claim, ClaimStatus, VerifiedClaim


@dataclass
class CausalTrace:
    """Trace of reasoning through causal inference (Tier 3)."""

    trace_id: str = field(default_factory=lambda: str(uuid4()))
    query: str = ""
    reasoning_steps: List[Dict[str, Any]] = field(default_factory=list)
    claim_verifications: List[Dict[str, Any]] = field(default_factory=list)
    causal_analysis: Dict[str, Any] | None = None
    confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class GroundedResponse:
    """Final response with all claims grounded and sourced."""

    response_id: str = field(default_factory=lambda: str(uuid4()))
    original_query: str = ""
    response_text: str = ""  # Reconstructed with source annotations
    original_response_text: str = ""  # Before reconstruction
    verified_claims: List[VerifiedClaim] = field(default_factory=list)
    unverified_claims: List[Claim] = field(default_factory=list)
    conflicts: List[Conflict] = field(default_factory=list)
    causal_trace: CausalTrace | None = None
    confidence_overall: float = 0.0  # Average of verified claims
    requires_human_review: bool = False
    claim_extraction_failed: bool = False  # #24275: the claims could not be extracted, unlike none found
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict for API serialization."""
        return {
            "response_id": self.response_id,
            "original_query": self.original_query,
            "response_text": self.response_text,
            "original_response_text": self.original_response_text,
            "verified_claims": [
                {
                    "claim_id": c.claim.claim_id,
                    "claim_text": c.claim.claim_text,
                    "kb_status": c.kb_status.value,
                    "confidence": round(c.confidence, 3),
                    "evidence": c.evidence,
                    "verification_method": c.verification_method,
                }
                for c in self.verified_claims
            ],
            "unverified_claims": [
                {
                    "claim_id": c.claim_id,
                    "claim_text": c.claim_text,
                    "confidence": round(c.confidence, 3),
                }
                for c in self.unverified_claims
            ],
            "conflicts": [
                {
                    "conflict_id": c.conflict_id,
                    "description": c.description,
                    "severity": c.severity,
                    "resolution": c.resolution.value,
                    "chosen_fact": c.chosen_fact,
                    "reasoning": c.reasoning,
                }
                for c in self.conflicts
            ],
            "confidence_overall": round(self.confidence_overall, 3),
            "requires_human_review": self.requires_human_review,
            "claim_extraction_failed": self.claim_extraction_failed,
            "timestamp": self.timestamp,
            "causal_trace": self.causal_trace.trace_id if self.causal_trace else None,
        }


def partition_claims(
    checked: List[Tuple[Claim, VerifiedClaim]],
) -> Tuple[List[VerifiedClaim], List[Claim], List[Conflict]]:
    """Split classified claims into verified, unverified and conflicts with the knowledge base."""
    verified_claims, unverified_claims, conflicts = [], [], []
    for claim, verified in checked:
        # UNKNOWN = not found in KB / needs research: it counts as unverified (#11834).
        if verified.kb_status in (ClaimStatus.UNVERIFIABLE, ClaimStatus.UNKNOWN):
            unverified_claims.append(claim)
        elif verified.kb_status == ClaimStatus.CONTRADICTS:
            description = f"Claim contradicts KB: {claim.claim_text}"
            conflicts.append(Conflict(claim_1_id=claim.claim_id, description=description, severity=Severity.HIGH.value))
            unverified_claims.append(claim)
        else:
            verified_claims.append(verified)
    return verified_claims, unverified_claims, conflicts
