# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Code existence verifier for claims-audit system."""

import re
from datetime import datetime, timezone
from typing import Optional

from .base import (
    BaseVerifier,
    VerificationConfidence,
    VerificationResult,
    VerificationStatus,
    search_tracked,
)


class CodeVerifier(BaseVerifier):
    """Verifies code existence claims."""

    CODE_PATTERNS = [
        r"\b[A-Z][a-zA-Z]+(?:Client|Service|Manager|Handler|Controller)\b",  # Class names
        r"\b[a-z_]+\(\)",  # Function calls
        r"module\s+\S+",  # Module references
        r"function\s+\S+",  # Function references
        r"class\s+\S+",  # Class references
    ]

    def can_verify(self, claim: dict) -> bool:
        """Check if claim mentions code entities."""
        text = claim.get("claim", "")
        category = claim.get("category", "")

        # Check if it's explicitly categorized as code. `infrastructure` is one
        # of these: "Uses ChromaDB client" names a dependency that either is
        # wired or is not, and with the category left out no verifier claimed
        # it and it went to MANUAL unread (#14986). CodeVerifier runs last in
        # ClaimsVerifier's chain, so this only picks up what Endpoint, Test and
        # Config declined.
        if category in ("features", "architecture", "infrastructure"):
            return True

        # Check if text mentions code-like entities
        return any(re.search(pattern, text) for pattern in self.CODE_PATTERNS)

    def verify(self, claim: dict) -> VerificationResult:
        """Verify code claim by searching for code entities."""
        text = claim.get("claim", "")

        # Extract code entity from claim
        entities = self._extract_code_entities(text)
        if not entities:
            return VerificationResult(
                status=VerificationStatus.MANUAL,
                confidence=VerificationConfidence.LOW,
                notes="Could not extract code entities from claim",
                last_verified=datetime.now(timezone.utc),
            )

        # Search for first entity in codebase
        entity = entities[0]
        search_results = self._search_code(entity)

        if search_results and search_results.get("count", 0) > 0:
            # Found code entity
            return VerificationResult(
                status=VerificationStatus.WIRED,
                confidence=VerificationConfidence.HIGH,
                evidence_path=search_results.get("file"),
                evidence_content=f"Found {search_results['count']} reference(s)",
                method=f"git grep '{entity}' in codebase",
                notes=f"Code entity '{entity}' found",
                last_verified=datetime.now(timezone.utc),
            )
        else:
            # Entity not found
            return VerificationResult(
                status=VerificationStatus.BROKEN,
                confidence=VerificationConfidence.MEDIUM,
                method=f"git grep '{entity}' in codebase",
                notes=f"Code entity '{entity}' not found",
                last_verified=datetime.now(timezone.utc),
            )

    def _extract_code_entities(self, text: str) -> list[str]:
        """Extract code entity names from claim text."""
        entities = []

        # Extract class-like names (PascalCase with known suffixes)
        class_pattern = (
            r"\b([A-Z][a-zA-Z]+(?:Client|Service|Manager|Handler|Controller|Router|Repository|Factory|Builder))\b"
        )
        entities.extend(re.findall(class_pattern, text))

        # Extract module names (snake_case or dots)
        module_pattern = r"\b([a-z_]+(?:\.[a-z_]+)+)\b"
        entities.extend(re.findall(module_pattern, text))

        # Extract identifiers in code-like contexts
        code_context_pattern = r"`([a-zA-Z_][a-zA-Z0-9_]*)`"
        entities.extend(re.findall(code_context_pattern, text))

        # Extract function/method names mentioned explicitly
        func_pattern = r"\b([a-z_][a-z0-9_]*)\(\)"
        entities.extend(re.findall(func_pattern, text))

        # Remove duplicates and generic terms
        generic_terms = {
            "module",
            "function",
            "class",
            "method",
            "service",
            "client",
            "handler",
        }
        entities = [e for e in entities if e.lower() not in generic_terms]

        return list(dict.fromkeys(entities))  # Remove duplicates, preserve order

    def _search_code(self, entity: str) -> Optional[dict]:
        """The first source file that names the entity, and how many lines do."""
        matches = search_tracked(self.repo_root, entity, ["*.py", "*.ts", "*.tsx", "*.js", "*.jsx", "*.vue"])
        return {"file": matches[0][0], "count": len(matches)} if matches else None
