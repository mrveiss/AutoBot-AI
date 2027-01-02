# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SecurityFinding dataclass for security analysis results.

Issue #712: Extracted from security_analyzer.py for modularity.
"""

import ast
from dataclasses import dataclass, field
from typing import Any, Dict, List

from code_intelligence.shared.ast_names import get_source_segment

from .constants import OWASP_MAPPING, SecuritySeverity, VulnerabilityType


@dataclass
class SecurityFinding:
    """Result of security analysis for a single finding."""

    vulnerability_type: VulnerabilityType
    severity: SecuritySeverity
    file_path: str
    line_start: int
    line_end: int
    description: str
    recommendation: str
    owasp_category: str
    cwe_id: str | None = None
    current_code: str = ""
    secure_alternative: str = ""
    confidence: float = 1.0
    false_positive_risk: str = "low"
    references: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert finding to dictionary for API responses."""
        return {
            "vulnerability_type": self.vulnerability_type.value,
            "severity": self.severity.value,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "description": self.description,
            "recommendation": self.recommendation,
            "owasp_category": self.owasp_category,
            "cwe_id": self.cwe_id,
            "current_code": self.current_code,
            "secure_alternative": self.secure_alternative,
            "confidence": self.confidence,
            "false_positive_risk": self.false_positive_risk,
            "references": self.references,
        }


def build_security_finding(
    file_path: str,
    lines: List[str],
    node: ast.AST,
    vuln_type: VulnerabilityType,
    severity: SecuritySeverity,
    description: str,
    recommendation: str,
    cwe_id: str,
    confidence: float,
    **extra: Any,
) -> SecurityFinding:
    """A finding located at *node*."""
    end = node.end_lineno or node.lineno
    extra.setdefault("current_code", get_source_segment(lines, node.lineno, node.lineno).strip())
    return SecurityFinding(
        vulnerability_type=vuln_type,
        severity=severity,
        file_path=file_path,
        line_start=node.lineno,
        line_end=end,
        description=description,
        recommendation=recommendation,
        owasp_category=OWASP_MAPPING[vuln_type],
        cwe_id=cwe_id,
        confidence=confidence,
        **extra,
    )
