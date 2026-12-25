# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Finding shapes of the code-intelligence analyze routes (#23164).

Each model mirrors the ``to_dict()`` of the scanner's result, so the generated
frontend types name the fields that are really sent.
"""

from typing import Any, Dict, List

from pydantic import BaseModel


class CodeIntelSecurityFinding(BaseModel):
    """One finding of ``POST /security/analyze`` (``SecurityFinding.to_dict``)."""

    vulnerability_type: str
    severity: str
    file_path: str
    line_start: int
    line_end: int
    description: str
    recommendation: str
    owasp_category: str
    cwe_id: str | None
    current_code: str
    secure_alternative: str
    confidence: float
    false_positive_risk: str
    references: List[str]


class CodeIntelPerformanceFinding(BaseModel):
    """One finding of ``POST /performance/analyze`` (``PerformanceIssue.to_dict``)."""

    issue_type: str
    severity: str
    file_path: str
    line_start: int
    line_end: int
    description: str
    recommendation: str
    estimated_complexity: str
    estimated_impact: str
    current_code: str
    optimized_code: str
    confidence: float
    potential_false_positive: bool
    false_positive_reason: str
    metrics: Dict[str, Any]


class CodeIntelRedisOptimization(BaseModel):
    """One entry of ``optimizations`` from ``POST /redis/analyze`` (``RedisOptimizationResult.to_dict``)."""

    optimization_type: str
    severity: str
    file_path: str
    line_start: int
    line_end: int
    description: str
    suggestion: str
    estimated_improvement: str
    current_code: str
    optimized_code: str
    operations_count: int
    metrics: Dict[str, Any]
