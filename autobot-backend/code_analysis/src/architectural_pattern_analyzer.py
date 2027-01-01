# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Architectural Pattern Analyzer using Redis and NPU acceleration

Analyzes codebase for architectural patterns, design issues, and structural improvements.

Refactoring History:
- Issue #394: Extracted to architectural_analysis package
  Reduced from 46 methods to 7 methods (85% reduction)
  Extracted: ComponentDiscovery, ComponentDependencyAnalyzer, CohesionCalculator,
  ComplexityCalculator, PatternDetector, IssueDetector
"""

import asyncio
import json
import time
from functools import partial
from pathlib import Path
from typing import Any, Dict, List

# Issue #394: Import from architectural_analysis package.
# #15914: bare, not relative. Every one of the 14 other sibling imports in
# this package is bare and every consumer imports this module as a top-level
# name, so the relative form made it unimportable by its own callers -- and
# `code_quality_dashboard`, which imports it, unimportable with it. No
# sys.path made both forms work at once.
from architectural_analysis import (
    ArchitecturalComponent,
    ArchitecturalIssue,
    ArchitecturalMetrics,
    ComponentDependencyAnalyzer,
    ComponentDiscovery,
    IssueDetector,
    PatternDetector,
)

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.logging_manager import get_logger
from autobot_shared.release_info import describe_analyzed_tree
from autobot_shared.ssot_constants import TTL_1_HOUR
from code_analysis.src.scan_target import scan_target

logger = get_logger(__name__)


class ArchitecturalPatternAnalyzer:
    """
    Analyzes architectural patterns and design quality.

    Issue #394: This class was refactored from 46 methods to 7 methods (85%
    reduction) by extracting ComponentDiscovery, ComponentDependencyAnalyzer,
    CohesionCalculator, ComplexityCalculator, PatternDetector, and
    IssueDetector into separate classes in the architectural_analysis package.

    Example:
        >>> analyzer = ArchitecturalPatternAnalyzer()
        >>> results = await analyzer.analyze_architecture(".", ["**/*.py"])
    """

    def __init__(self, redis_client=None):
        """
        Initialize the architectural pattern analyzer.

        Args:
            redis_client: Optional Redis client for caching
        """
        self.redis_client = redis_client  # Lazy init if None (#2725)
        # #15914: `self.config = config` stood here. The class carried
        # `from src.config import config` when it was written; #142 (2025-11-18)
        # dropped the import and left the assignment, so every
        # ArchitecturalPatternAnalyzer() raised NameError from that day on.
        # Removed rather than re-imported: nothing in the repo reads
        # `.config` off this object, so restoring the import would
        # reinstate dead weight. Same call as #6733 and #14634.

        # Caching keys
        self.ARCHITECTURE_KEY = "architecture_analysis:components"
        self.ISSUES_KEY = "architecture_analysis:issues"

        # Issue #394: Delegate to extracted classes
        self._component_discovery = ComponentDiscovery()
        self._dependency_analyzer = ComponentDependencyAnalyzer()
        self._pattern_detector = PatternDetector()
        self._issue_detector = IssueDetector(self._dependency_analyzer)

        logger.info("Architectural Pattern Analyzer initialized")

    async def _ensure_redis(self):
        """Lazy-init async Redis client on first use (#2725)."""
        if self.redis_client is None:
            from autobot_shared.redis_client import get_async_redis_client

            self.redis_client = await get_async_redis_client()

    async def analyze_architecture(self, root_path: str = ".", patterns: List[str] = None) -> Dict[str, Any]:
        """
        Analyze architectural patterns and design quality.

        Args:
            root_path: Root directory to analyze
            patterns: Glob patterns for files to include

        Returns:
            Dictionary containing analysis results
        """
        start_time = time.time()
        patterns = patterns or ["**/*.py"]

        # Clear previous analysis cache
        await self._clear_cache()

        logger.info(f"Analyzing architectural patterns in {root_path}")

        # Discover architectural components
        logger.info("Discovering architectural components")
        components = await self._component_discovery.discover_components(root_path, patterns)
        logger.info(f"Found {len(components)} architectural components")

        # Analyze dependencies and relationships
        logger.info("Analyzing dependencies and relationships")
        dependencies = await self._analyze_dependencies(components)

        # Detect design patterns
        logger.info("Detecting design patterns")
        detected_patterns = await self._pattern_detector.detect_patterns(
            root_path, patterns, partial(self._component_discovery._should_skip_file, root=Path(root_path))
        )

        # Identify architectural issues
        logger.info("Identifying architectural issues")
        issues = await self._issue_detector.identify_issues(components, dependencies)

        # Calculate architectural metrics
        metrics = self._issue_detector.calculate_metrics(components, issues)

        # Generate improvement recommendations
        recommendations = await self._issue_detector.generate_recommendations(issues)

        analysis_time = time.time() - start_time

        # Issue #1183: Delegate result building to extracted helper
        results = self._build_architecture_results(
            components,
            issues,
            detected_patterns,
            recommendations,
            metrics,
            analysis_time,
            await asyncio.to_thread(describe_analyzed_tree, Path(root_path)),
        )

        # Cache results
        await self._cache_results(results)

        logger.info(f"Architectural analysis complete in {analysis_time:.2f}s")
        return results

    @staticmethod
    def _build_architecture_results(
        components: List[ArchitecturalComponent],
        issues: List[ArchitecturalIssue],
        detected_patterns: List[Any],
        recommendations: List[Any],
        metrics: ArchitecturalMetrics,
        analysis_time: float,
        analyzed_tree: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build the architecture analysis results dictionary.

        Issue #1183: Extracted from analyze_architecture() to reduce function length.
        """
        return {
            # #17583: a deployed copy can differ from the repository, so the report names the tree it read, by kind
            # and commit and without a path.
            "analyzed_tree": analyzed_tree,
            "total_components": len(components),
            # #15908: was also "architectural_issues", shadowed by the list
            # below. Last-wins meant this count never reached a caller, and
            # analyze_architecture.py printed the list where it wanted a number.
            "architectural_issues_count": len(issues),
            "design_patterns_found": len(detected_patterns),
            "architecture_score": metrics.architecture_score,
            "analysis_time_seconds": analysis_time,
            "components": [c.to_dict() for c in components],
            "architectural_issues": [issue.to_dict() for issue in issues],
            "detected_patterns": detected_patterns,
            "recommendations": recommendations,
            "metrics": metrics.to_dict(),
        }

    async def _analyze_dependencies(self, components: List[ArchitecturalComponent]) -> Dict[str, List[str]]:
        """Analyze dependencies between components."""
        return {component.graph_key: component.dependencies for component in components}

    async def _cache_results(self, results: Dict[str, Any]) -> None:
        """Cache analysis results in Redis."""
        await self._ensure_redis()
        if self.redis_client:
            try:
                key = self.ARCHITECTURE_KEY
                value = json.dumps(results, default=str)
                await self.redis_client.setex(key, TTL_1_HOUR, value)
            except Exception as e:
                logger.warning(f"Failed to cache results: {e}")

    async def _clear_cache(self) -> None:
        """Clear analysis cache."""
        await self._ensure_redis()
        if self.redis_client:
            try:
                cursor = 0
                while True:
                    cursor, keys = await self.redis_client.scan(cursor, match="architecture_analysis:*", count=100)
                    if keys:
                        await self.redis_client.delete(*keys)
                    if cursor == 0:
                        break
            except Exception as e:
                logger.warning(f"Failed to clear cache: {e}")


# Re-export types for backward compatibility
__all__ = [
    "ArchitecturalPatternAnalyzer",
    "ArchitecturalComponent",
    "ArchitecturalIssue",
    "ArchitecturalMetrics",
]


async def main():
    """Example usage of architectural pattern analyzer."""
    analyzer = ArchitecturalPatternAnalyzer()

    root, patterns = scan_target()
    results = await analyzer.analyze_architecture(root_path=root, patterns=patterns)

    # Print summary
    print("\n=== Architectural Pattern Analysis Results ===")  # noqa: print
    tree = results["analyzed_tree"]
    print(f"Analyzed tree: {tree['kind']}, commit {tree['commit'] or 'unknown'}")  # noqa: print
    print(f"Total components: {results['total_components']}")  # noqa: print
    print(f"Architectural issues: {results['architectural_issues_count']}")  # noqa: print
    print(f"Design patterns found: {results['design_patterns_found']}")  # noqa: print
    print(f"Architecture score: {results['architecture_score']}/100")  # noqa: print
    print(f"Analysis time: {results['analysis_time_seconds']:.2f}s")  # noqa: print

    # Print detailed metrics
    metrics = results["metrics"]
    print("\n=== Architectural Metrics ===")  # noqa: print
    print(f"Coupling score: {metrics['coupling_score']}/100 (lower is better)")  # noqa: print
    print(f"Cohesion score: {metrics['cohesion_score']}/100")  # noqa: print
    print(f"Pattern adherence: {metrics['pattern_adherence_score']}/100")  # noqa: print
    print(f"Maintainability index: {metrics['maintainability_index']}/100")  # noqa: print


if __name__ == "__main__":
    pass

    run_or_schedule(main())
