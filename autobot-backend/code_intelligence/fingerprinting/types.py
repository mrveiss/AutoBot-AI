# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Fingerprinting Types Module

Contains enums and data classes for the code fingerprinting system.
Extracted from code_fingerprinting.py as part of Issue #381 refactoring.
"""

import ast
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Tuple

from autobot_shared.code_graph import compute_node_id, module_path_from_rel_path, project_relative_path
from autobot_shared.status_enums import Severity

# =============================================================================
# Enums and Constants
# =============================================================================


class CloneType(Enum):
    """Classification of code clone types."""

    TYPE_1 = "type_1"  # Exact clones (identical code)
    TYPE_2 = "type_2"  # Renamed clones (variable/function names changed)
    TYPE_3 = "type_3"  # Near-miss clones (statements modified)
    TYPE_4 = "type_4"  # Semantic clones (functionally equivalent)


class FingerprintType(Enum):
    """Types of fingerprints generated."""

    AST_STRUCTURAL = "ast_structural"  # Based on AST structure
    AST_NORMALIZED = "ast_normalized"  # Normalized identifiers
    SEMANTIC = "semantic"  # Based on data/control flow
    TOKEN_SEQUENCE = "token_sequence"  # nosec B105  # enum value for fingerprint strategy type, not a credential


#: An exact subset of the canonical ladder (#18098). The occurrence-count meaning of
#: each rung -- INFO single, LOW 2-3, MEDIUM 4-6, HIGH 7+, CRITICAL large -- is decided by
#: the detector that assigns it, not by the enum, so nothing is lost by aliasing.
CloneSeverity = Severity


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class CodeFragment:
    """Represents a code fragment that can be fingerprinted."""

    file_path: str
    start_line: int
    end_line: int
    source_code: str
    ast_node: ast.AST | None = None
    fragment_type: str = "unknown"  # function, class, block, etc.
    entity_name: str = ""
    # #13470: the class this fragment sits in, or None at module level. Recorded
    # so ``node_id`` can be class-qualified — a bare method name is ambiguous and
    # cannot be joined to anything.
    parent_class: str | None = None

    def __hash__(self) -> int:
        """
        Generate hash for use in sets and dictionaries.

        Returns:
            Hash value based on file path and line numbers
        """
        return hash((self.file_path, self.start_line, self.end_line))

    def __eq__(self, other: object) -> bool:
        """
        Check equality with another CodeFragment.

        Args:
            other: Object to compare with

        Returns:
            True if fragments have same file path and line range
        """
        if not isinstance(other, CodeFragment):
            return False
        return (
            self.file_path == other.file_path
            and self.start_line == other.start_line
            and self.end_line == other.end_line
        )

    @property
    def line_count(self) -> int:
        """Get the number of lines in this fragment."""
        return self.end_line - self.start_line + 1

    @property
    def node_id(self) -> str:
        """Canonical code-graph id for this fragment (#13470).

        The same function computes the same id here, in ``code_indexer`` and in
        ``call_graph``, but the graph stores ids per code source (#21010):
        ``<source_id>:<module>.<name>``. A fragment does not know its source, so
        this id is the source-LESS tail: to join a finding to its graph node, the
        caller that knows the source prefixes ``f"{source_id}:"`` (see
        ``services.knowledge.code_graph_scope.scoped_module_path``). Empty when this
        fragment has no entity name — a fragment that names nothing cannot be identified.

        The path is made project-relative first. The detector walks with
        ``rglob`` from whatever root it was given, which in production is
        ``PATH.PROJECT_ROOT`` — an absolute path. Feeding that to the identity
        scheme produced ids prefixed with the deploy root
        (``.opt.autobot.autobot-backend.services…``) while the graph, which
        relativises before extracting, produced ``autobot-backend.services…``.
        The two never joined, and nothing said so.
        """
        if not self.entity_name:
            return ""
        return compute_node_id(
            self.entity_name,
            module_path_from_rel_path(project_relative_path(self.file_path)),
            self.parent_class,
        )


@dataclass
class Fingerprint:
    """A fingerprint representing code structure or semantics."""

    hash_value: str
    fingerprint_type: FingerprintType
    fragment: CodeFragment
    normalized_tokens: List[str] = field(default_factory=list)
    structural_features: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "hash_value": self.hash_value,
            "fingerprint_type": self.fingerprint_type.value,
            "file_path": self.fragment.file_path,
            "start_line": self.fragment.start_line,
            "end_line": self.fragment.end_line,
            "entity_name": self.fragment.entity_name,
            # #13470: canonical code-graph id, so a finding can be joined to the
            # node the graph holds for the same function.
            "node_id": self.fragment.node_id,
            "line_count": self.fragment.line_count,
            "structural_features": self.structural_features,
        }


@dataclass
class CloneInstance:
    """Represents a single instance of a clone."""

    fragment: CodeFragment
    fingerprint: Fingerprint
    similarity_score: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "file_path": self.fragment.file_path,
            "start_line": self.fragment.start_line,
            "end_line": self.fragment.end_line,
            "entity_name": self.fragment.entity_name,
            # #13470: canonical code-graph id, so a finding can be joined to the
            # node the graph holds for the same function.
            "node_id": self.fragment.node_id,
            "line_count": self.fragment.line_count,
            "similarity_score": self.similarity_score,
            "source_preview": self._get_source_preview(),
        }

    def _get_source_preview(self, max_lines: int = 5) -> str:
        """
        Get a preview of the source code.

        Args:
            max_lines: Maximum number of lines to include in preview

        Returns:
            Source code preview with ellipsis if truncated
        """
        lines = self.fragment.source_code.split("\n")[:max_lines]
        if len(self.fragment.source_code.split("\n")) > max_lines:
            lines.append("...")
        return "\n".join(lines)


@dataclass
class CloneGroup:
    """A group of code fragments that are clones of each other."""

    clone_type: CloneType
    severity: CloneSeverity
    instances: List[CloneInstance]
    canonical_fingerprint: str
    similarity_range: Tuple[float, float]  # (min, max) similarity
    total_duplicated_lines: int
    refactoring_suggestion: str = ""
    estimated_effort: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "clone_type": self.clone_type.value,
            "severity": self.severity.value,
            "instance_count": len(self.instances),
            "instances": [i.to_dict() for i in self.instances],
            "canonical_fingerprint": self.canonical_fingerprint,
            "similarity_range": {
                "min": self.similarity_range[0],
                "max": self.similarity_range[1],
            },
            "total_duplicated_lines": self.total_duplicated_lines,
            "refactoring_suggestion": self.refactoring_suggestion,
            "estimated_effort": self.estimated_effort,
        }


@dataclass
class CloneDetectionReport:
    """Complete report of clone detection analysis."""

    scan_path: str
    total_files: int
    total_fragments: int
    clone_groups: List[CloneGroup]
    clone_type_distribution: Dict[str, int]
    severity_distribution: Dict[str, int]
    total_duplicated_lines: int
    duplication_percentage: float
    top_cloned_files: List[Dict[str, Any]]
    refactoring_priorities: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "scan_path": self.scan_path,
            "total_files": self.total_files,
            "total_fragments": self.total_fragments,
            "total_clone_groups": len(self.clone_groups),
            "clone_groups": [g.to_dict() for g in self.clone_groups],
            "clone_type_distribution": self.clone_type_distribution,
            "severity_distribution": self.severity_distribution,
            "total_duplicated_lines": self.total_duplicated_lines,
            "duplication_percentage": round(self.duplication_percentage, 2),
            "top_cloned_files": self.top_cloned_files,
            "refactoring_priorities": self.refactoring_priorities,
        }
