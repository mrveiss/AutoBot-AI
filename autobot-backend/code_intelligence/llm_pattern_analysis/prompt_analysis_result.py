# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Prompt analysis result.

Split out of ``data_models.py`` so ``prompt_analyzer.py`` (which builds one) and
``PromptTemplate.analyze`` (which calls the analyzer) no longer import each other (#17586).
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List

from code_intelligence.llm_pattern_analysis.types import PromptIssueType


@dataclass
class PromptAnalysisResult:
    """
    Result of prompt analysis with integrated logic.

    Fixes Feature Envy: Encapsulates analysis data with its operations (Issue #312)
    """

    issues: List[PromptIssueType] = field(default_factory=list)
    estimated_tokens: int = 0
    variables: List[str] = field(default_factory=list)

    def get_suggestions(self, prompt_text: str) -> List[str]:
        """
        Generate improvement suggestions based on detected issues.

        Args:
            prompt_text: Original prompt text for context

        Returns:
            List of improvement suggestions
        """
        suggestions = []

        # Get issue-specific suggestions
        for issue in self.issues:
            suggestions.append(issue.get_suggestion())

        # Add length-based suggestions
        if self.estimated_tokens > 2000:
            suggestions.append(f"Consider reducing prompt length (~{self.estimated_tokens} tokens)")

        return suggestions

    def has_issue(self, issue_type: PromptIssueType) -> bool:
        """Check if a specific issue type is present."""
        return issue_type in self.issues

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "issues": [issue.value for issue in self.issues],
            "estimated_tokens": self.estimated_tokens,
            "variables": self.variables,
        }
