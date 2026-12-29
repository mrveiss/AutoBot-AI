# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Base verifier interface for claims-audit system."""

import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import List, Optional, Tuple

from autobot_shared.paths import scrubbed_git_env


class VerificationStatus(Enum):
    """Status of claim verification."""

    WIRED = "wired"  # Claim verified, evidence exists and is current
    PARTIAL = "partial"  # Claim partially verified, needs manual review
    BROKEN = "broken"  # Claim contradicted by evidence or evidence missing
    MANUAL = "manual"  # Requires human verification


class VerificationConfidence(Enum):
    """Confidence level of verification."""

    HIGH = "high"  # Strong evidence, automated verification passed
    MEDIUM = "medium"  # Partial evidence or needs some interpretation
    LOW = "low"  # Weak evidence or unclear results


@dataclass
class VerificationResult:
    """Result of claim verification."""

    status: VerificationStatus
    confidence: VerificationConfidence
    evidence_path: Optional[str] = None
    evidence_content: Optional[str] = None
    method: Optional[str] = None
    notes: Optional[str] = None
    last_verified: Optional[datetime] = None

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON serialization."""
        return {
            "status": self.status.value,
            "confidence": self.confidence.value,
            "evidence_path": self.evidence_path,
            "evidence_content": self.evidence_content,
            "method": self.method,
            "notes": self.notes,
            "last_verified": (self.last_verified.isoformat() if self.last_verified else None),
        }


class SearchFailed(RuntimeError):
    """The search gave no answer. That says nothing about the claim, so it must not read as "not found"."""


#: This tool's own tests quote sample endpoints and class names, which are not evidence.
_NOT_EVIDENCE = ":(exclude).claude/skills/claims-audit"


def search_tracked(
    repo_root: str, text: str, pathspecs: List[str], ignore_case: bool = False
) -> List[Tuple[str, int, str]]:
    """Every (file, line, content) in tracked files that holds *text* literally. Raises SearchFailed."""
    argv = ["git", "-C", repo_root, "grep", "-z", "-n", "-I", "-F", "--no-color"]
    if ignore_case:
        argv.append("-i")
    argv += ["-e", text, "--", *pathspecs, _NOT_EVIDENCE]
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            env=scrubbed_git_env(),  # an inherited GIT_DIR outranks -C and would search another repository
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SearchFailed(str(e)) from e
    # 1 is "no match"; anything else means git could not search, or was killed (a negative code).
    if result.returncode not in (0, 1):
        raise SearchFailed(result.stderr.strip() or f"git ended with {result.returncode}")
    # With -z the fields are NUL-separated, so a ":" in a file name or in the content cannot shift them.
    matches = (record.split("\0", 2) for record in result.stdout.split("\n") if "\0" in record)
    return [(file, int(number), content.strip()) for file, number, content in matches]


class BaseVerifier(ABC):
    """Base interface for claim verifiers."""

    def __init__(self, repo_root: str):
        """Initialize verifier with repository root path.

        Args:
            repo_root: Path to repository root directory
        """
        self.repo_root = repo_root

    @abstractmethod
    def verify(self, claim: dict) -> VerificationResult:
        """Verify a claim.

        Args:
            claim: Claim dictionary with 'claim' (the text) and 'source' fields; extracted ones have 'category'

        Returns:
            VerificationResult with status, confidence, and evidence
        """

    @abstractmethod
    def can_verify(self, claim: dict) -> bool:
        """Check if this verifier can handle the given claim.

        Args:
            claim: Claim dictionary

        Returns:
            True if this verifier can verify the claim
        """
