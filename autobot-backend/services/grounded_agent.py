# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
GroundedAgent - Tier 4 (Knowledge Grounding) Service

Orchestrates claim classification → verification → conflict resolution → grounded response
generation. Integrates with Tier 3 (causal inference) to provide reasoning transparency.

Issue: #4070 (Knowledge Grounding Tier 4)
Core functionality:
- Extract claims from agent responses
- Classify each claim (IN_KB, UNKNOWN, CONTRADICTS)
- Verify claims against knowledge base and external sources
- Resolve conflicts with causal reasoning
- Reconstruct response with source annotations and confidence scores
- Trace reasoning chain through Tier 3 for user transparency

Data flow:
1. User query → Initial response (from agent/LLM)
2. Extract claims via structured extraction
3. Classify claims against KB
4. Verify unknown/contradicting claims
5. Resolve conflicts using causal inference
6. Reconstruct response with annotations
7. Return GroundedResponse with full provenance
"""

import re
import time
from typing import Any, Dict, List

from api.knowledge_grounding_models import Conflict, ConflictResolution
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_config import CLAIM_VERIFICATION_ENABLED
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER
from knowledge.search_filters import filter_for_user_id
from knowledge_factory import get_or_create_knowledge_base
from llm_shared.response_failure import response_failed
from llm_shared.types import LLMType
from services.ai_stack_client import get_ai_stack_client
from services.causal_inference_engine import CausalInferenceEngine
from services.grounded_agent_models import (
    CausalTrace,
    GroundedResponse,
)
from services.grounding_stats import record_conflict_resolved, record_grounding_stats
from services.knowledge_grounding_models import (
    Claim,
    ClaimStatus,
    VerificationMethod,
    VerifiedClaim,
)

logger = get_logger(__name__)


def _make_claim_verifier(knowledge_base):
    """Lazy import of ClaimVerifier to avoid circular imports at module load.

    Exposed as a module-level function so tests can patch it.
    """
    from services.claim_verifier import ClaimVerifier  # noqa: PLC0415

    return ClaimVerifier(knowledge_base=knowledge_base)


class GroundedAgent:
    """
    Main orchestrator for knowledge grounding (Tier 4).

    Orchestrates the full claim verification pipeline:
    1. Extract claims from response
    2. Classify claims against KB
    3. Verify unknown/contradicting claims
    4. Resolve conflicts
    5. Reconstruct response with annotations
    6. Trace reasoning through causal inference
    """

    def __init__(self, app=None) -> None:
        """Initialize GroundedAgent with optional FastAPI app."""
        self.app = app
        self.kb = None
        self.llm_service = None
        self.causal_engine = None
        self.redis_client = None

    async def _init_dependencies(self) -> None:
        """Lazy-load dependencies on first use."""
        if self.kb is None and self.app:
            self.kb = await get_or_create_knowledge_base(self.app, force_refresh=False)
        if self.llm_service is None:
            self.llm_service = get_ai_stack_client()
        if self.redis_client is None:
            self.redis_client = await get_async_redis_client()
        if self.causal_engine is None:
            self.causal_engine = CausalInferenceEngine()

    @with_error_handling(
        category=ErrorCategory.SERVER_ERROR,
        operation="respond_with_grounding",
        error_code_prefix="GROUNDING",
    )
    async def respond_with_grounding(
        self,
        user_query: str,
        agent_response: str,
        context: Dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> GroundedResponse:
        """
        Main entry point: Ground an agent response with KB verification.

        Workflow:
        1. Extract claims from response
        2. Classify each claim (IN_KB, UNKNOWN, CONTRADICTS)
        3. Verify unknown/contradicting claims
        4. Resolve conflicts
        5. Reconstruct response with sources/confidence
        6. Trace verification chain through Tier 3

        Args:
            user_query: Original user query
            agent_response: Response to ground
            context: Optional context dict (metadata, conversation_id, etc.)
            user_id: The user the KB is read as (#16665); None grounds on no KB facts

        Returns:
            GroundedResponse with all claims grounded and sourced
        """
        await self._init_dependencies()
        start_time = time.time()

        logger.info(
            "Grounding response for query: %s...",
            user_query[:100],
        )

        # 1. Extract claims
        claims = await self._extract_claims(user_query, agent_response)
        logger.info("Extracted %d claims from response", len(claims))

        # 2. Classify claims against KB
        verified_claims = []
        unverified_claims = []
        conflicts = []

        for claim in claims:
            verified = await self._classify_and_verify_claim(claim, user_id)
            # UNKNOWN = not found in KB / needs research — it must count as
            # unverified, not verified (#11834: _classify_and_verify_claim
            # returns UNKNOWN, never UNVERIFIABLE, so unknown claims were
            # silently reported as verified with confidence 0.0).
            if verified.kb_status in (ClaimStatus.UNVERIFIABLE, ClaimStatus.UNKNOWN):
                unverified_claims.append(claim)
            elif verified.kb_status == ClaimStatus.CONTRADICTS:
                conflicts.append(
                    Conflict(
                        claim_1_id=claim.claim_id,
                        description=f"Claim contradicts KB: {claim.claim_text}",
                        severity="high",
                    )
                )
                unverified_claims.append(claim)
            else:
                verified_claims.append(verified)

        logger.info(
            "Classified: %d verified, %d unverified, %d conflicts",
            len(verified_claims),
            len(unverified_claims),
            len(conflicts),
        )

        # 3. Reconstruct response with sources
        reconstructed_text = await self._reconstruct_response(agent_response, verified_claims)

        # 4. Trace reasoning through Tier 3
        causal_trace = await self._trace_verification_chain(
            user_query, agent_response, verified_claims, unverified_claims
        )

        # 5. Calculate overall confidence
        overall_confidence = (
            sum(c.confidence for c in verified_claims) / len(verified_claims) if verified_claims else 0.0
        )

        # 6. Determine if review needed
        requires_review = len(unverified_claims) > 0 or len(conflicts) > 0 or overall_confidence < 0.6

        # Build response
        grounded = GroundedResponse(
            original_query=user_query,
            response_text=reconstructed_text,
            original_response_text=agent_response,
            verified_claims=verified_claims,
            unverified_claims=unverified_claims,
            conflicts=conflicts,
            causal_trace=causal_trace,
            confidence_overall=overall_confidence,
            requires_human_review=requires_review,
            metadata=context or {},
        )

        logger.info(
            "Grounding complete (%.2fs): confidence=%.2f, requires_review=%s",
            time.time() - start_time,
            overall_confidence,
            requires_review,
        )

        await self._record_grounding_stats(
            claims_extracted=len(claims),
            verified_claims=verified_claims,
            conflicts_created=len(conflicts),
            overall_confidence=overall_confidence,
        )

        return grounded

    async def _record_grounding_stats(
        self,
        claims_extracted: int,
        verified_claims: List[VerifiedClaim],
        conflicts_created: int,
        overall_confidence: float,
    ) -> None:
        """Write this response's real ``grounding:stats`` counters (#14981), best-effort.

        The counters live in services/grounding_stats.py; this binds the agent's client.
        """
        await record_grounding_stats(
            self.redis_client, claims_extracted, verified_claims, conflicts_created, overall_confidence
        )

    async def _extract_claims(self, query: str, response: str) -> List[Claim]:
        """
        Extract atomic claims from response using LLM.

        Uses structured extraction to identify individual factual claims
        in the response text.

        Args:
            query: User query
            response: Agent response

        Returns:
            List of extracted Claim objects
        """
        prompt = f"""Extract individual factual claims from this response.

User Query: {query}

Response: {response}

For each claim, provide:
1. Claim text (exact phrase)
2. Subject (what entity is it about?)
3. Predicate (what relationship/property?)
4. Object (what is the value?)
5. Confidence (0.0-1.0, how confident is this claim?)

Format as JSON array of objects with fields: claim_text, subject, predicate, object, confidence"""

        try:
            response_obj = await self.llm_service.chat(
                messages=[{"role": "user", "content": prompt}],
                llm_type=LLMType.EXTRACTION,
                temperature=0.1,
                max_tokens=1024,
                structured_output=True,  # #10599 §3.4: prevent silent JSON drops
            )
            if response_failed(response_obj, what="claim extraction"):
                return []
            return self._parse_claims(response_obj.content)
        except Exception as e:
            logger.error("Error extracting claims: %s", e)
            return []

    def _parse_claims(self, content: str) -> List[Claim]:
        """Parse the extraction response into Claim objects; unparsable JSON yields none."""
        # Parse JSON response — structured_output=True asks the provider for
        # valid JSON; the fence-stripping fallback in _extract_json_object
        # covers providers that ignore the flag (#10672).
        import json

        from judges import _extract_json_object

        try:
            claims_data = _extract_json_object(content)
        except json.JSONDecodeError:
            logger.warning("Failed to parse claim extraction JSON")
            claims_data = []

        built = (self._build_claim(item) for item in claims_data)
        return [claim for claim in built if claim is not None]

    @staticmethod
    def _build_claim(item) -> "Claim | None":
        """Build one Claim from raw LLM JSON; a bad item is skipped, never fatal.

        Items with a malformed field (non-numeric or out-of-range confidence) are
        skipped with a WARNING, matching how a non-dict item is skipped, so one
        bad item cannot drop the good claims in the same response.
        """
        if not isinstance(item, dict):
            return None
        try:
            return Claim(
                claim_text=item.get("claim_text", ""),
                subject=item.get("subject", ""),
                predicate=item.get("predicate", ""),
                object=item.get("object", ""),
                confidence=float(item.get("confidence", 0.0)),
            )
        except (ValueError, TypeError) as e:
            logger.warning("Skipping malformed claim item: %s", e)
            return None

    async def _classify_and_verify_claim(self, claim: Claim, user_id: str | None = None) -> VerifiedClaim:
        """Classify claim against KB and verify if needed.

        When AUTOBOT_CLAIM_VERIFICATION_ENABLED=true, UNKNOWN claims are escalated
        to ClaimVerifier for a second RAG pass with research-agent fallback (#10602).
        """
        if not self.kb:
            return VerifiedClaim(claim=claim, kb_status=ClaimStatus.UNKNOWN, confidence=0.0)

        try:
            # Issue #13024: canonical search() has no search_mode kwarg, and
            # limit=... routes to the "Enhanced" dict-returning path this
            # method's List-shaped handling below can't consume -- use top_k
            # to stay on the Basic (List[Dict]) path.
            # Issue #13009: exclude quarantined research facts (#12622) --
            # this is a general classification read, not the corroboration
            # pipeline (services/claim_verifier.py) invoked below on escalation.
            search_results = await self.kb.search(
                query=claim.claim_text,
                top_k=5,
                filters=RESEARCH_QUARANTINE_FILTER,
            )
            search_results = await filter_for_user_id(search_results or [], self.kb, user_id)  # #16665

            if not search_results:
                return await self._escalate_to_claim_verifier(claim, "No matching KB facts found", user_id)

            best_match = search_results[0]
            match_confidence = best_match.get("similarity_score", 0.0)
            fact_id = best_match.get("fact_id", "")

            if match_confidence > 0.85:
                status = ClaimStatus.IN_KB
            elif match_confidence > 0.5:
                status = ClaimStatus.VERIFIED
            else:
                return await self._escalate_to_claim_verifier(claim, best_match.get("content", "")[:200], user_id)

            return VerifiedClaim(
                claim=claim,
                kb_status=status,
                kb_source=fact_id,
                confidence=match_confidence,
                evidence=[best_match.get("content", "")[:200]],
                verification_method=VerificationMethod.KB_LOOKUP.value,
            )

        except Exception as e:
            logger.error("Error classifying claim: %s", e)
            return VerifiedClaim(
                claim=claim,
                kb_status=ClaimStatus.UNKNOWN,
                confidence=0.0,
                evidence=[f"Classification error: {str(e)[:100]}"],
            )

    async def _escalate_to_claim_verifier(
        self, claim: Claim, kb_evidence: str, user_id: str | None = None
    ) -> VerifiedClaim:
        """Escalate a low-confidence claim to ClaimVerifier when enabled (#10602).

        Returns UNKNOWN VerifiedClaim when CLAIM_VERIFICATION_ENABLED=false (default).
        When enabled, runs ClaimVerifier.kb_rag_search + research-agent escalation
        and maps the result back into GroundedAgent's VerifiedClaim type.
        """
        if not CLAIM_VERIFICATION_ENABLED:
            return VerifiedClaim(
                claim=claim,
                kb_status=ClaimStatus.UNKNOWN,
                confidence=0.0,
                evidence=[kb_evidence] if kb_evidence else ["No matching KB facts found"],
                verification_method=VerificationMethod.KB_LOOKUP.value,
            )

        try:
            verifier = _make_claim_verifier(self.kb)
            rag_result = await verifier.kb_rag_search(claim.claim_text, user_id)

            if rag_result and rag_result.confidence >= 0.7:
                logger.info(
                    "ClaimVerifier RAG confidence %.2f for claim: %s...",
                    rag_result.confidence,
                    claim.claim_text[:60],
                )
                status = ClaimStatus.VERIFIED if rag_result.confidence >= 0.8 else ClaimStatus.UNKNOWN
                evidence = [m.text[:200] for m in rag_result.matches[:2]] if rag_result.matches else []
                return VerifiedClaim(
                    claim=claim,
                    kb_status=status,
                    confidence=rag_result.confidence,
                    evidence=evidence,
                    verification_method=VerificationMethod.CLAIM_VERIFIER_RAG.value,
                )
        except Exception as exc:
            logger.warning("ClaimVerifier escalation failed (non-fatal): %s", exc)

        return VerifiedClaim(
            claim=claim,
            kb_status=ClaimStatus.UNKNOWN,
            confidence=0.0,
            evidence=[kb_evidence] if kb_evidence else [],
            verification_method=VerificationMethod.KB_LOOKUP.value,
        )

    async def _reconstruct_response(
        self,
        original: str,
        verified_claims: List[VerifiedClaim],
    ) -> str:
        """
        Reconstruct response with source annotations and confidence badges.

        Injects:
        - Source citations from KB
        - Confidence scores
        - Uncertainty markers for unverified claims

        Example: "Latency increased [KB: monitoring, 0.95 confidence]"

        Args:
            original: Original response text
            verified_claims: List of verified claims with sources

        Returns:
            Reconstructed response with annotations
        """
        reconstructed = original

        for verified in verified_claims:
            if verified.kb_source and verified.confidence > 0.7:
                # Find claim text in response and annotate it. Match
                # case-insensitively — LLM-extracted claims routinely differ in
                # case from the source text — but keep the response's original
                # casing in the output so the text isn't rewritten (#11248).
                claim_text = verified.claim.claim_text
                match = re.search(re.escape(claim_text), reconstructed, re.IGNORECASE)
                if match:
                    matched = match.group(0)
                    annotation = f"{matched} [KB source, {verified.confidence:.0%} confidence]"
                    reconstructed = reconstructed[: match.start()] + annotation + reconstructed[match.end() :]

        return reconstructed

    async def _trace_verification_chain(
        self,
        query: str,
        response: str,
        verified_claims: List[VerifiedClaim],
        unverified_claims: List[Claim],
    ) -> CausalTrace | None:
        """
        Use Tier 3 (CausalInferenceEngine) to trace reasoning.

        Explains:
        - Why did we choose KB vs research vs agent?
        - What was the verification chain?
        - Dependencies between claims
        - Overall reasoning confidence

        Args:
            query: Original query
            response: Original response
            verified_claims: Claims that were verified
            unverified_claims: Claims that couldn't be verified

        Returns:
            CausalTrace with reasoning transparency
        """
        try:
            trace = CausalTrace(
                query=query,
                reasoning_steps=[
                    {
                        "step": "claim_extraction",
                        "total_claims": len(verified_claims) + len(unverified_claims),
                        "verified": len(verified_claims),
                    },
                    {
                        "step": "kb_classification",
                        "kb_matches": sum(1 for c in verified_claims if c.kb_status == ClaimStatus.IN_KB),
                        "unknown": len(unverified_claims),
                    },
                ],
                claim_verifications=[
                    {
                        "claim": c.claim.claim_text,
                        "status": c.kb_status.value,
                        "confidence": c.confidence,
                        "method": c.verification_method,
                    }
                    for c in verified_claims
                ],
                confidence=(
                    sum(c.confidence for c in verified_claims) / len(verified_claims) if verified_claims else 0.0
                ),
            )

            return trace

        except Exception as e:
            logger.error("Error tracing verification chain: %s", e)
            return None

    async def resolve_conflict(
        self,
        conflict_id: str,
        chosen_fact_id: str,
        reasoning: str,
    ) -> Dict[str, Any]:
        """
        Manually resolve a conflict.

        Called when human reviews a conflict and chooses which fact/claim
        is correct. Updates the conflict status and may update KB.

        Args:
            conflict_id: Conflict ID to resolve
            chosen_fact_id: Chosen fact ID
            reasoning: Human reasoning for the choice

        Returns:
            Resolution result
        """
        logger.info("Resolving conflict %s to fact %s", conflict_id, chosen_fact_id)

        # Store resolution in Redis. get_async_redis_client is typed
        # Redis | None (None when Redis is disabled or the circuit breaker is
        # open) — a human's resolution must never be silently dropped, so fail
        # explicitly instead of crashing with AttributeError on None (#11834).
        redis = await get_async_redis_client()
        if redis is None:
            raise RuntimeError(f"Cannot persist resolution for conflict {conflict_id}: Redis unavailable")
        await redis.hset(
            f"conflict:{conflict_id}",
            mapping={
                "resolved_at": time.time(),
                "chosen_fact": chosen_fact_id,
                "reasoning": reasoning,
                "status": ConflictResolution.RESOLVED.value,
            },
        )

        await record_conflict_resolved(redis, conflict_id)

        return {
            "status": "success",
            "conflict_id": conflict_id,
            "resolved": True,
            "chosen_fact": chosen_fact_id,
        }


_grounded_agent_instance: GroundedAgent | None = None


def get_grounded_agent(app=None) -> GroundedAgent:
    """
    Get or create the GroundedAgent singleton.

    Args:
        app: Optional FastAPI app instance

    Returns:
        GroundedAgent instance
    """
    global _grounded_agent_instance
    if _grounded_agent_instance is None:
        _grounded_agent_instance = GroundedAgent(app=app)
    return _grounded_agent_instance
