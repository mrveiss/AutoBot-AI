# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What every performance rule needs to report a finding (#24524)."""

import ast
from dataclasses import dataclass
from typing import Any, List

from code_intelligence.shared.ast_names import get_source_segment

from .types import PerformanceIssue, PerformanceIssueType, PerformanceSeverity


@dataclass(frozen=True)
class RuleContext:
    """The file under analysis."""

    file_path: str
    lines: List[str]

    def issue(
        self,
        node: ast.AST,
        issue_type: PerformanceIssueType,
        severity: PerformanceSeverity,
        description: str,
        recommendation: str,
        complexity: str,
        impact: str,
        confidence: float,
        **extra: Any,
    ) -> PerformanceIssue:
        """A finding located at *node*."""
        end = node.end_lineno or node.lineno
        extra.setdefault("current_code", get_source_segment(self.lines, node.lineno, min(end, node.lineno + 5)))
        return PerformanceIssue(
            issue_type=issue_type,
            severity=severity,
            file_path=self.file_path,
            line_start=node.lineno,
            line_end=end,
            description=description,
            recommendation=recommendation,
            estimated_complexity=complexity,
            estimated_impact=impact,
            confidence=confidence,
            **extra,
        )
