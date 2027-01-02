# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Redis Operation Optimizer

Identifies optimization opportunities in Redis usage patterns including:
- Pipeline opportunities (sequential operations that can be batched)
- Lua script candidates (complex atomic operations)
- Data structure optimizations (using more efficient Redis types)
- Connection pooling analysis (connection management patterns)
- Cache invalidation strategies

Part of Issue #220 - Redis Operation Optimizer
Parent Epic: #217 - Advanced Code Intelligence
"""

import ast
from pathlib import Path
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from code_intelligence.python_files import TEST_FILE_PATTERN, discover_files, matches_exclusion, read_source_text
from code_intelligence.redis_analysis import batching_rules, flow_rules, usage_rules
from code_intelligence.redis_analysis.clients import RedisClients
from code_intelligence.redis_analysis.operations import collect_operations
from code_intelligence.redis_analysis.types import (
    OptimizationSeverity,
    RedisOperation,
    RedisOptimizationResult,
    RedisOptimizationType,
)
from code_intelligence.shared.scope_walk import iter_in_context
from code_intelligence.shared.suppression import ScanResults, drop_suppressed, keep_suppressed_count

logger = get_logger(__name__)

__all__ = [
    "OptimizationSeverity",
    "RedisOperation",
    "RedisOptimizationResult",
    "RedisOptimizationType",
    "RedisOptimizer",
    "analyze_redis_usage",
    "keep_suppressed_count",
]


class RedisOptimizer:
    """
    Redis Operation Optimizer for AutoBot codebase.

    Analyzes Python files for Redis usage patterns and identifies
    optimization opportunities including:
    - Pipeline opportunities for batching
    - Lua script candidates for atomicity
    - Data structure improvements
    - Connection management patterns
    """

    def __init__(self, project_root: str | None = None):
        """
        Initialize the Redis optimizer.

        Args:
            project_root: Root directory of the project to analyze
        """
        self.project_root = Path(project_root) if project_root else Path.cwd()
        self.results: List[RedisOptimizationResult] = []
        self.total_files_scanned: int = 0  # Issue #686: Track total files analyzed

    def _run_all_detectors(
        self, file_path: str, tree: ast.AST, source_lines: List[str]
    ) -> List[RedisOptimizationResult]:
        """Run all optimization detectors on the parsed file."""
        contexts = list(iter_in_context(tree))
        clients = RedisClients(tree, contexts)
        operations = collect_operations(contexts, clients, source_lines)
        return [
            *batching_rules.find_sequential_operations(file_path, tree, operations, source_lines),
            *batching_rules.find_loop_operations(file_path, operations),
            *flow_rules.find_read_then_write(file_path, tree, operations, source_lines),
            *usage_rules.find_hash_candidates(file_path, operations),
            *usage_rules.find_keys_usage(file_path, operations),
            *usage_rules.find_missing_expiry(file_path, operations),
            *usage_rules.find_direct_connections(file_path, contexts, source_lines),
            *usage_rules.find_blocking_redis_calls(file_path, contexts, clients, source_lines),
        ]

    def analyze_file(self, file_path: str) -> ScanResults:
        """
        Analyze a single Python file for Redis optimizations.

        Args:
            file_path: Path to the Python file

        Returns:
            Optimization results found in the file, less those a ``# noqa`` suppresses
        """
        tree = None
        try:
            source = read_source_text(file_path)
            tree = ast.parse(source)
            findings = self._run_all_detectors(file_path, tree, source.split("\n"))
            return drop_suppressed(
                findings, source, lambda _: frozenset(), lambda found: (found.line_start, found.line_end)
            )

        except SyntaxError as e:
            logger.warning("Syntax error parsing %s: %s", file_path, e)
        except Exception as e:
            logger.error("Error analyzing %s: %s", file_path, e)

        failed = ScanResults()
        failed.files_not_analysed = 1
        failed.rule_failed = tree is not None
        return failed

    def _get_default_exclude_patterns(self) -> List[str]:
        """Return default patterns to exclude from analysis."""
        return [TEST_FILE_PATTERN, "**/tests/**"]

    def _is_path_excluded(self, rel_path: str, exclude_patterns: List[str]) -> bool:
        """Check if a relative path matches any exclusion pattern."""
        return matches_exclusion(rel_path, exclude_patterns)

    def analyze_directory(
        self,
        directory: str | None = None,
        exclude_patterns: List[str] | None = None,
        max_files: int = 500,
    ) -> List[RedisOptimizationResult]:
        """
        Analyze Python files in a directory for Redis optimizations.

        Args:
            directory: Directory to analyze (defaults to project root)
            exclude_patterns: Glob patterns to exclude
            max_files: Stop after scanning this many files (#1034)

        Returns:
            List of all optimization results
        """
        self.results = ScanResults()
        self.total_files_scanned = 0  # Issue #686: Reset counter
        target_dir = Path(directory) if directory else self.project_root
        exclude_patterns = exclude_patterns or self._get_default_exclude_patterns()
        python_files = discover_files(target_dir, ("*.py",))

        for file_path in python_files:
            if self.total_files_scanned >= max_files:
                logger.warning("Hit max_files limit (%d), stopping scan", max_files)
                break
            rel_path = str(file_path.relative_to(target_dir))
            if not self._is_path_excluded(rel_path, exclude_patterns):
                self.total_files_scanned += 1
                self.results.absorb(self.analyze_file(str(file_path)))

        logger.info(
            "Analyzed %d files, found %d optimizations",
            self.total_files_scanned,
            len(self.results),
        )
        return self.results

    def _count_results_by_category(self) -> tuple[Dict[str, int], Dict[str, int]]:
        """Count optimization results by severity and type.

        Aggregates results into dictionaries keyed by severity level
        and optimization type for summary reporting. Issue #620.

        Returns:
            Tuple of (by_severity dict, by_type dict)
        """
        by_severity: Dict[str, int] = {}
        by_type: Dict[str, int] = {}

        for result in self.results:
            sev = result.severity.value
            opt_type = result.optimization_type.value
            by_severity[sev] = by_severity.get(sev, 0) + 1
            by_type[opt_type] = by_type.get(opt_type, 0) + 1

        return by_severity, by_type

    def _get_priority_findings(self, severity: OptimizationSeverity) -> List[Dict[str, Any]]:
        """Get findings filtered by severity level.

        Filters optimization results to return only those matching
        the specified severity level. Issue #620.

        Args:
            severity: The severity level to filter by

        Returns:
            List of finding dictionaries matching the severity
        """
        return [r.to_dict() for r in self.results if r.severity == severity]

    def get_summary(self) -> Dict[str, Any]:
        """
        Get summary of optimization findings.

        Issue #620: Refactored with extracted helper methods.
        Issue #686: Uses exponential decay scoring to prevent score overflow.
        """
        # Import scoring utilities
        from code_intelligence.shared.scoring import (
            calculate_score_from_severity_counts,
            get_grade_from_score,
        )

        if not self.results:
            return {
                "total_optimizations": 0,
                "by_severity": {},
                "by_type": {},
                "estimated_improvements": [],
                "redis_health_score": 100.0,
                "grade": "A",
                "files_analyzed": self.total_files_scanned,
                "files_with_issues": 0,
                "suppressed_findings": getattr(self.results, "suppressed_findings", 0),
                "files_not_analysed": getattr(self.results, "files_not_analysed", 0),
            }

        # Count by category (Issue #620: extracted helper)
        by_severity, by_type = self._count_results_by_category()

        # Issue #686: Use exponential decay scoring
        redis_health_score = calculate_score_from_severity_counts(by_severity)

        # Issue #686: Use total_files_scanned instead of files with issues
        files_analyzed = (
            self.total_files_scanned if self.total_files_scanned > 0 else len(set(r.file_path for r in self.results))
        )

        return {
            "total_optimizations": len(self.results),
            "by_severity": by_severity,
            "by_type": by_type,
            "redis_health_score": redis_health_score,
            "grade": get_grade_from_score(redis_health_score),
            "files_analyzed": files_analyzed,
            "files_with_issues": len(set(r.file_path for r in self.results)),
            "critical_findings": self._get_priority_findings(OptimizationSeverity.CRITICAL),
            "high_priority": self._get_priority_findings(OptimizationSeverity.HIGH),
            "suppressed_findings": getattr(self.results, "suppressed_findings", 0),
            "files_not_analysed": getattr(self.results, "files_not_analysed", 0),
        }


# Convenience function for quick analysis
def analyze_redis_usage(
    path: str,
    exclude_patterns: List[str] | None = None,
) -> Dict[str, Any]:
    """
    Analyze Redis usage in a file or directory.

    Args:
        path: File or directory path to analyze
        exclude_patterns: Patterns to exclude

    Returns:
        Analysis results with optimization suggestions
    """
    optimizer = RedisOptimizer()
    path_obj = Path(path)

    if path_obj.is_file():
        results = optimizer.analyze_file(str(path_obj))
    else:
        results = optimizer.analyze_directory(str(path_obj), exclude_patterns)

    return {
        "results": [r.to_dict() for r in results],
        "summary": optimizer.get_summary(),
    }
