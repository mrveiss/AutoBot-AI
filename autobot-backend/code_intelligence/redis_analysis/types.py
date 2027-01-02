# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Finding types and data classes of the Redis analysis (Issue #220)."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List

from autobot_shared.status_enums import Severity

#: An exact subset of the canonical ladder, so an alias rather than a class (#18098).
#: Breakdowns that used to iterate this enum iterate `Severity.finding_ladder()` so the
#: wire keeps its five keys.
OptimizationSeverity = Severity


class RedisOptimizationType(Enum):
    """Types of Redis optimizations detected."""

    # Pipeline opportunities
    SEQUENTIAL_GETS = "sequential_gets"
    SEQUENTIAL_SETS = "sequential_sets"
    LOOP_OPERATIONS = "loop_operations"
    MULTI_KEY_FETCH = "multi_key_fetch"

    # Lua script candidates
    READ_MODIFY_WRITE = "read_modify_write"
    CONDITIONAL_SET = "conditional_set"
    ATOMIC_INCREMENT = "atomic_increment"
    COMPLEX_TRANSACTION = "complex_transaction"

    # Data structure optimizations
    STRING_TO_HASH = "string_to_hash"
    LIST_TO_SORTED_SET = "list_to_sorted_set"
    INEFFICIENT_SCAN = "inefficient_scan"
    MISSING_EXPIRY = "missing_expiry"

    # Connection patterns
    CONNECTION_PER_REQUEST = "connection_per_request"
    MISSING_POOL = "missing_pool"
    BLOCKING_IN_ASYNC = "blocking_in_async"

    # Cache patterns
    NO_CACHE_INVALIDATION = "no_cache_invalidation"
    STALE_CACHE_RISK = "stale_cache_risk"
    CACHE_STAMPEDE_RISK = "cache_stampede_risk"


@dataclass
class RedisOperation:
    """Represents a single Redis operation in code."""

    operation: str  # get, set, hget, etc.
    line_number: int
    key_pattern: str | None = None
    is_async: bool = False
    in_loop: bool = False
    context: str = ""  # surrounding code context
    scope: int = 0  # id of the function (or module) that makes the call
    loop: int = 0  # id of the innermost loop around it, 0 outside a loop
    node: Any = None  # the ast.Call


@dataclass
class RedisOptimizationResult:
    """Result of Redis optimization analysis for a single finding."""

    optimization_type: RedisOptimizationType
    severity: OptimizationSeverity
    file_path: str
    line_start: int
    line_end: int
    description: str
    suggestion: str
    estimated_improvement: str
    current_code: str = ""
    optimized_code: str = ""
    operations_affected: List[RedisOperation] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "optimization_type": self.optimization_type.value,
            "severity": self.severity.value,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "description": self.description,
            "suggestion": self.suggestion,
            "estimated_improvement": self.estimated_improvement,
            "current_code": self.current_code,
            "optimized_code": self.optimized_code,
            "operations_count": len(self.operations_affected),
            "metrics": self.metrics,
        }
