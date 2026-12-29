# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""HTTP endpoint verifier for claims-audit system."""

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


class EndpointVerifier(BaseVerifier):
    """Verifies HTTP endpoint claims."""

    # Letters only truncated every path that carries anything else:
    # `/api/users/123` came back as `/api/users/`, and _search_endpoint then
    # grepped for the collection route instead of the one the claim was about,
    # reporting WIRED against the wrong evidence. Digits, hyphens and `{param}`
    # placeholders are ordinary path segments and belong in the class (#14986).
    _PATH_SEGMENT = r"[a-z0-9_/{}-]+"

    ENDPOINT_PATTERNS = [
        rf"/api/{_PATH_SEGMENT}",  # API endpoints
        rf"(GET|POST|PUT|DELETE|PATCH)\s+/{_PATH_SEGMENT}",  # HTTP methods with paths
        r"endpoint:\s*['\"]([^'\"]+)['\"]",  # Quoted endpoint declarations
    ]

    def can_verify(self, claim: dict) -> bool:
        """Check if claim mentions an HTTP endpoint."""
        text = claim.get("claim", "").lower()
        return any(re.search(pattern, text, re.IGNORECASE) for pattern in self.ENDPOINT_PATTERNS)

    def verify(self, claim: dict) -> VerificationResult:
        """Verify endpoint claim by searching codebase for router/endpoint definitions."""
        text = claim.get("claim", "")

        # Extract endpoint path from claim
        endpoint = self._extract_endpoint(text)
        if not endpoint:
            return VerificationResult(
                status=VerificationStatus.MANUAL,
                confidence=VerificationConfidence.LOW,
                notes="Could not extract endpoint path from claim",
                last_verified=datetime.now(timezone.utc),
            )

        # Search for endpoint definition in codebase
        search_results = self._search_endpoint(endpoint)

        if search_results:
            # Found endpoint definition
            return VerificationResult(
                status=VerificationStatus.WIRED,
                confidence=VerificationConfidence.HIGH,
                evidence_path=search_results.get("file"),
                evidence_content=search_results.get("match"),
                method=f"git grep of the quoted path '{endpoint}' in Python files",
                notes=f"Endpoint {endpoint} found in router definition",
                last_verified=datetime.now(timezone.utc),
            )
        else:
            # Endpoint not found
            return VerificationResult(
                status=VerificationStatus.BROKEN,
                confidence=VerificationConfidence.HIGH,
                method=f"git grep of the quoted path '{endpoint}' in Python files",
                notes=f"Endpoint {endpoint} not found in codebase",
                last_verified=datetime.now(timezone.utc),
            )

    def _extract_endpoint(self, text: str) -> Optional[str]:
        """Extract endpoint path from claim text."""
        # Try to match /api/... patterns
        for pattern in self.ENDPOINT_PATTERNS:
            match = re.search(pattern, text)
            if match:
                # Extract just the path part
                matched_text = match.group(0)
                path_match = re.search(r"/\S+", matched_text)
                if path_match:
                    return path_match.group(0).rstrip('",;.:)')
        return None

    def _search_endpoint(self, endpoint: str) -> Optional[dict]:
        """The first quoted use of the path in Python code."""
        for file, line, content in search_tracked(self.repo_root, f'"{endpoint}"', ["*.py"]):
            return {"file": f"{file}:{line}", "match": content[:200]}
        return None
