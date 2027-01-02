# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Development Speedup Agent

Advanced code analysis using NPU worker and Redis for development acceleration.
Focuses on finding duplicates, patterns, optimization opportunities, and code quality improvements.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

import aiofiles

from agents.development_speedup_duplicates import scan_duplicates
from agents.development_speedup_patterns import (
    ANTI_PATTERNS,
    CAMEL_CASE_FUNCTION,
    COMPLEX_CONDITION_PATTERNS,
    DEAD_CODE_PATTERNS,
    IMPORT_LINE,
    MISSING_DOCSTRING,
    TODO_PATTERN_NAME,
)
from agents.npu_code_search_agent import get_npu_code_search
from agents.npu_code_search_scan import (
    CodeIndexError,
    FileCounts,
    PatternScan,
    ScanPattern,
    index_failed,
    scan_patterns,
    too_large,
)
from api.source_scope import analysis_scope
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.security.path_validator import stays_in_root
from autobot_shared.singleton_factory import lazy_singleton

logger = get_logger(__name__)

# Issue #380: Module-level tuple for import statement prefixes
_IMPORT_PREFIXES = ("import ", "from ")
_WORD = re.compile(r"\w+")


@dataclass
class SpeedupCodePattern:
    """Represents a recurring code pattern"""

    pattern_type: str
    description: str
    occurrences: List[Tuple[str, int]]
    confidence: float
    suggestion: str
    capped: bool = False  # there are more occurrences than were collected


@dataclass
class RefactoringOpportunity:
    """Represents a refactoring opportunity"""

    opportunity_type: str
    file_path: str
    line_range: Tuple[int, int]
    description: str
    complexity_score: float
    potential_benefit: str


@dataclass
class CodeQualityIssue:
    """Represents a code quality issue"""

    issue_type: str
    severity: str  # low, medium, high, critical
    file_path: str
    line_number: int
    description: str
    suggestion: str


class DevelopmentSpeedupAgent:
    """
    Advanced development acceleration agent using NPU and Redis.

    Capabilities:
    - Duplicate code detection with similarity analysis
    - Code pattern recognition and optimization suggestions
    - Import optimization and dependency analysis
    - Dead code detection
    - Refactoring opportunity identification
    - Architecture pattern analysis
    - Code quality consistency checking
    """

    def __init__(self):
        """Initialize the development speedup agent"""
        self.logger = get_logger(f"{__name__}.{self.__class__.__name__}")
        # NPU code search agent (lazy initialization) and Redis
        self.npu_code_search = get_npu_code_search()
        self.redis_client = get_redis_client(async_client=False)

        # Cache prefixes
        self.analysis_cache_prefix = "autobot:analysis:cache:"
        self.pattern_cache_prefix = "autobot:patterns:cache:"
        self.duplicate_cache_prefix = "autobot:duplicates:cache:"

        # Analysis thresholds
        self.duplicate_threshold = 0.85  # Similarity threshold for duplicates
        self.min_duplicate_lines = 5  # Minimum lines for duplicate detection
        self.complexity_threshold = 10  # Cyclomatic complexity threshold
        self.cache_ttl = 7200  # 2 hours cache

    def _build_analysis_report(self, root_path: str, results: List[Any]) -> Dict[str, Any]:
        """Build analysis report from task results (Issue #398: extracted)."""
        report_keys = [
            "duplicate_code",
            "code_patterns",
            "import_analysis",
            "dead_code",
            "refactoring_opportunities",
            "quality_issues",
        ]
        report = {
            "analysis_timestamp": asyncio.get_running_loop().time(),
            "root_path": root_path,
        }
        report.update(zip(report_keys, results))
        return report

    async def _cache_analysis_report(self, root_path: str, report: Dict[str, Any]) -> None:
        """Cache analysis report to Redis (Issue #398: extracted)."""
        cache_key = f"{self.analysis_cache_prefix}{hashlib.md5(root_path.encode(), usedforsecurity=False).hexdigest()}"
        try:
            await asyncio.to_thread(self.redis_client.setex, cache_key, self.cache_ttl, json.dumps(report))
        except Exception as exc:  # the analysis is finished; only its cached copy is lost
            self.logger.warning("Analysis report not cached: %s", type(exc).__name__)

    async def _index_root(self, root_path: str) -> str:
        """Index ``root_path`` alone and return its scope; this tool has no code source (#20402).

        A root that cannot be indexed raises, so it never reads as "nothing found" (#24409).
        """
        scope = analysis_scope(root_path)
        result = await self.npu_code_search.index_codebase(root_path, force_reindex=False, source_id=scope)
        if not os.path.isdir(root_path) or index_failed(result):
            raise CodeIndexError("The code index could not be built")
        return scope

    async def _scan_root(self, root_path: str, patterns: Dict[str, ScanPattern]) -> PatternScan:
        """Index ``root_path``, then match over its files."""
        scope = await self._index_root(root_path)
        return await scan_patterns(self.npu_code_search, scope, patterns, root=root_path)

    async def _run_sections(self, root_path: str) -> List[Any]:
        """The six analyses at once, after ONE index run; a failed one cancels the rest (#24409)."""
        await self._index_root(root_path)
        tasks = [
            asyncio.create_task(section(root_path))
            for section in (
                self.find_duplicate_code,
                self.identify_code_patterns,
                self.analyze_imports_and_dependencies,
                self.detect_dead_code,
                self.find_refactoring_opportunities,
                self.analyze_code_quality_consistency,
            )
        ]
        try:
            return await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def analyze_codebase_comprehensive(self, root_path: str) -> Dict[str, Any]:
        """Perform comprehensive codebase analysis (Issue #398: refactored)."""
        self.logger.info("Starting comprehensive codebase analysis: %s", root_path)

        results = await self._run_sections(root_path)
        report = self._build_analysis_report(root_path, results)
        report["recommendations"] = self._generate_recommendations(report)
        await self._cache_analysis_report(root_path, report)

        return report

    async def find_duplicate_code(self, root_path: str, min_lines: int | None = None) -> Dict[str, Any]:
        """Find duplicate code blocks by content hashing; ``min_lines`` is this call's block size."""
        self.logger.info("Analyzing duplicate code...")
        python_files = await self._get_files_by_extension(root_path, [".py"])
        return await scan_duplicates(python_files, min_lines or self.min_duplicate_lines)

    async def identify_code_patterns(self, root_path: str) -> Dict[str, Any]:
        """Identify recurring code patterns (Issue #398: refactored)."""
        self.logger.info("Identifying code patterns...")

        scan = await self._scan_root(root_path, {p.name: p.scan for p in ANTI_PATTERNS})
        patterns = [
            SpeedupCodePattern(
                pattern_type=p.name,
                description=f"Found {'at least ' if p.name in scan.capped else ''}{len(hits)} occurrences of {p.name}",
                occurrences=[(h.file_path, h.line_number) for h in hits],
                confidence=0.9,
                suggestion=p.suggestion,
                capped=p.name in scan.capped,
            )
            for p in ANTI_PATTERNS
            if (hits := scan.hits[p.name])
        ]

        return {
            "total_patterns": len(patterns),
            "patterns": [self._pattern_to_dict(p) for p in patterns],
            "high_priority_issues": len(scan.hits[TODO_PATTERN_NAME]),
            "capped": bool(scan.capped),
            "files": scan.files.to_dict(),
        }

    def _extract_module_name(self, import_line: str) -> str | None:
        """Extract module name from import statement (Issue #334 - extracted helper)."""
        if not import_line.startswith(_IMPORT_PREFIXES):
            return None
        if "import" not in import_line:
            return None
        parts = import_line.split()
        if len(parts) < 2:
            return None
        return parts[1].split(".")[0]

    def _count_import_modules(self, import_results) -> Dict[str, int]:
        """Count module usage from import results (Issue #334 - extracted helper)."""
        import_stats = defaultdict(int)
        for result in import_results:
            try:
                import_line = result.content.strip()
                module = self._extract_module_name(import_line)
                if module:
                    import_stats[module] += 1
            except Exception as e:
                self.logger.error("Error analyzing import %s: %s", result.content, e)
        return import_stats

    @staticmethod
    def _bound_names(import_line: str) -> List[str]:
        """The names an ``import a, b as c`` line binds: here ``a`` and ``c``."""
        names = []
        for part in import_line[len("import ") :].split("#")[0].split(";")[0].split(","):
            words = part.split()
            if not words:
                continue
            name = words[words.index("as") + 1] if "as" in words[:-1] else words[0].split(".")[0]
            if name.isidentifier():
                names.append(name)
        return names

    def _unused_in_file(self, content: str, hits: List[Any]) -> List[Dict[str, Any]]:
        """The ``import`` lines of one file binding a name that appears nowhere else in it."""
        words = Counter(_WORD.findall(content))
        return [
            {"file": hit.file_path, "line": hit.line_number, "import": hit.content}
            for hit in hits
            if hit.content.startswith("import ") and any(words[n] == 1 for n in self._bound_names(hit.content))
        ]

    async def _find_unused_imports(self, root_path: str, hits: List[Any]) -> List[Dict[str, Any]]:
        """Unused imports among ``hits``, reading each file once through the index's read gate."""
        by_file: Dict[str, List[Any]] = defaultdict(list)
        for hit in hits:
            by_file[hit.file_path].append(hit)
        unused: List[Dict[str, Any]] = []
        for path, file_hits in by_file.items():
            try:
                _, content = await self.npu_code_search._read_indexed(path, os.path.realpath(root_path))
            except Exception as e:
                self.logger.error("Failed to read file %s: %s", path, e)
                continue
            unused.extend(await asyncio.to_thread(self._unused_in_file, content, file_hits))
        return unused

    async def analyze_imports_and_dependencies(self, root_path: str) -> Dict[str, Any]:
        """Analyze import patterns and suggest optimizations"""
        self.logger.info("Analyzing imports and dependencies...")

        scan = await self._scan_root(root_path, {"imports": IMPORT_LINE})
        import_results = scan.hits["imports"]
        import_stats = self._count_import_modules(import_results)

        unused_imports = await self._find_unused_imports(root_path, import_results)

        return {
            "import_statistics": dict(import_stats),
            "most_used_modules": sorted(import_stats.items(), key=lambda x: x[1], reverse=True)[:10],
            "potential_unused_imports": unused_imports[:20],
            "total_potential_unused_imports": len(unused_imports),
            "capped": bool(scan.capped),
            "files": scan.files.to_dict(),
            "optimization_suggestions": [
                "Consider using relative imports for internal modules",
                "Group imports by type (standard library, third-party, local)",
                "Remove unused imports to improve load time",
            ],
        }

    async def detect_dead_code(self, root_path: str) -> Dict[str, Any]:
        """Detect potentially dead or unreachable code"""
        self.logger.info("Detecting dead code...")

        scan = await self._scan_root(root_path, {p.name: p.scan for p in DEAD_CODE_PATTERNS})
        indicators = [
            {
                "type": name,
                "file": hit.file_path,
                "line": hit.line_number,
                "content": hit.content,
                "suggestion": "Review and remove if truly unreachable",
            }
            for name, hits in scan.hits.items()
            for hit in hits
        ]

        return {
            "potential_dead_code": indicators,
            "total_issues": len(indicators),
            "capped": bool(scan.capped),
            "files": scan.files.to_dict(),
        }

    async def find_refactoring_opportunities(self, root_path: str) -> Dict[str, Any]:
        """Identify refactoring opportunities to improve code quality"""
        self.logger.info("Finding refactoring opportunities...")

        long_functions, files_left_out, long_files = await self._find_long_functions(root_path)
        conditions, conditions_capped, condition_files = await self._find_complex_conditions(root_path)
        opportunities = long_functions + conditions

        return {
            "refactoring_opportunities": [self._opportunity_to_dict(o) for o in opportunities],
            "total_opportunities": len(opportunities),
            "high_priority": len([o for o in opportunities if o.complexity_score > 8]),
            "capped": files_left_out or conditions_capped,
            "files": condition_files.widest(long_files).to_dict(),
        }

    async def analyze_code_quality_consistency(self, root_path: str) -> Dict[str, Any]:
        """Analyze code quality and consistency across the codebase"""
        self.logger.info("Analyzing code quality consistency...")

        scan = await self._scan_root(root_path, {"naming": CAMEL_CASE_FUNCTION, "docs": MISSING_DOCSTRING})
        quality_issues = self._naming_issues(scan.hits["naming"]) + self._documentation_issues(scan.hits["docs"])

        return {
            "quality_issues": [self._quality_issue_to_dict(q) for q in quality_issues],
            "total_issues": len(quality_issues),
            "critical_issues": len([q for q in quality_issues if q.severity == "critical"]),
            "capped": bool(scan.capped),
            "files": scan.files.to_dict(),
            "recommendations": [
                "Establish and enforce consistent naming conventions",
                "Add docstrings to all public functions and classes",
                "Use type hints for better code clarity",
                "Consider using automated code formatters (black, isort)",
            ],
        }

    # Helper methods
    async def _get_files_by_extension(self, root_path: str, extensions: List[str]) -> List[str]:
        """Get all files with specified extensions"""
        from code_intelligence.python_files import ANALYSIS_EXCLUDE_DIRS, is_excluded  # heavy package (#12887)

        if not os.path.isdir(root_path):
            raise CodeIndexError("There is no such directory to analyze")

        def _walk_files():
            """Walk directory tree and collect files with matching extensions."""
            files = []
            for root, dirs, filenames in os.walk(root_path):
                # Skip common ignore directories
                dirs[:] = [
                    d
                    for d in dirs
                    if not d.startswith(".")
                    and not is_excluded(Path(root) / d, Path(root_path), ANALYSIS_EXCLUDE_DIRS)  # #21004
                    and stays_in_root(os.path.join(root, d), root_path)  # #12358: no source checkout
                ]

                found = (os.path.join(root, name) for name in filenames if name.endswith(tuple(extensions)))
                files.extend(path for path in found if stays_in_root(path, root_path))
            return files

        return await asyncio.to_thread(_walk_files)

    def _check_function_length(self, node: ast.FunctionDef, file_path: str) -> "RefactoringOpportunity" | None:
        """Check if function is too long (Issue #334 - extracted helper)."""
        if not hasattr(node, "end_lineno") or not node.end_lineno:
            return None
        func_length = node.end_lineno - node.lineno
        if func_length <= 50:
            return None
        return RefactoringOpportunity(
            opportunity_type="Long Function",
            file_path=file_path,
            line_range=(node.lineno, node.end_lineno),
            description=f"Function '{node.name}' is {func_length} lines long",
            complexity_score=min(func_length / 10, 10),
            potential_benefit="Extract smaller functions for better readability and testability",
        )

    def _analyze_file_for_long_functions(self, content: str, file_path: str) -> List["RefactoringOpportunity"]:
        """Analyze single file for long functions (Issue #334 - extracted helper)."""
        opportunities = []
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return opportunities

        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            opportunity = self._check_function_length(node, file_path)
            if opportunity:
                opportunities.append(opportunity)

        return opportunities

    async def _find_long_functions(self, root_path: str) -> Tuple[List[RefactoringOpportunity], bool, FileCounts]:
        """Long functions in the first 20 Python files, whether any file was left out, and what was read."""
        opportunities, counts = [], FileCounts()
        python_files = await self._get_files_by_extension(root_path, [".py"])

        for file_path in python_files[:20]:  # Limit to prevent timeout
            counts.seen += 1
            if too_large(file_path):
                counts.left_out_large += 1
                continue
            try:
                async with aiofiles.open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = await f.read()

                found = await asyncio.to_thread(self._analyze_file_for_long_functions, content, file_path)
                opportunities.extend(found)
                counts.read += 1
            except FileNotFoundError:
                counts.removed += 1
            except Exception as e:
                self.logger.error("Failed to analyze %s: %s", file_path, e)
                counts.not_read += 1

        return opportunities, len(python_files) > 20 or bool(counts.left_out_large), counts

    async def _find_complex_conditions(self, root_path: str) -> Tuple[List[RefactoringOpportunity], bool, FileCounts]:
        """Find complex conditional statements that could be simplified"""
        scan = await self._scan_root(root_path, COMPLEX_CONDITION_PATTERNS)
        opportunities = [
            RefactoringOpportunity(
                opportunity_type="Complex Condition",
                file_path=hit.file_path,
                line_range=(hit.line_number, hit.line_number),
                description="Complex conditional statement found",
                complexity_score=7.0,
                potential_benefit="Extract condition logic into well-named functions",
            )
            for hits in scan.hits.values()
            for hit in hits
        ]
        return opportunities, bool(scan.capped), scan.files

    def _naming_issues(self, hits: List[Any]) -> List[CodeQualityIssue]:
        """Naming convention violations."""
        return [
            CodeQualityIssue(
                issue_type="Naming Convention",
                severity="medium",
                file_path=hit.file_path,
                line_number=hit.line_number,
                description="Function name not in snake_case",
                suggestion="Use snake_case for function names in Python",
            )
            for hit in hits
        ]

    def _documentation_issues(self, hits: List[Any]) -> List[CodeQualityIssue]:
        """Functions without a docstring."""
        return [
            CodeQualityIssue(
                issue_type="Missing Documentation",
                severity="low",
                file_path=hit.file_path,
                line_number=hit.line_number,
                description="Function missing docstring",
                suggestion="Add docstring following Google style guide",
            )
            for hit in hits
        ]

    def _generate_recommendations(self, analysis_report: Dict[str, Any]) -> List[str]:
        """Generate actionable recommendations based on analysis"""
        recommendations = []

        # Duplicate code recommendations
        duplicates = analysis_report.get("duplicate_code", {})
        if duplicates.get("total_duplicates", 0) > 0:
            recommendations.append(
                f"🔄 Remove {duplicates['total_duplicates']} duplicate code blocks to reduce "
                f"maintenance burden and save {duplicates.get('potential_savings', {}).get('lines_of_code', 0)} lines"
            )

        # Pattern recommendations
        patterns = analysis_report.get("code_patterns", {})
        if patterns.get("high_priority_issues", 0) > 0:
            recommendations.append(
                f"⚠️ Address {patterns['high_priority_issues']} high-priority technical debt items (TODO/FIXME)"
            )

        # Import recommendations
        import_analysis = analysis_report.get("import_analysis", {})
        unused_imports = import_analysis.get("total_potential_unused_imports", 0)
        if unused_imports > 0:
            recommendations.append(f"📦 Remove {unused_imports} potentially unused imports")

        # Refactoring recommendations
        refactoring = analysis_report.get("refactoring_opportunities", {})
        if refactoring.get("high_priority", 0) > 0:
            recommendations.append(
                f"🔧 Refactor {refactoring['high_priority']} high-complexity functions for better maintainability"
            )

        # Quality recommendations
        quality = analysis_report.get("quality_issues", {})
        if quality.get("critical_issues", 0) > 0:
            recommendations.append(f"🏆 Fix {quality['critical_issues']} critical code quality issues")

        return recommendations

    # Conversion methods for serialization
    def _pattern_to_dict(self, pattern: SpeedupCodePattern) -> Dict[str, Any]:
        """Convert SpeedupCodePattern dataclass to serializable dictionary."""
        return {
            "pattern_type": pattern.pattern_type,
            "description": pattern.description,
            "occurrences": pattern.occurrences[:10],  # Limit to first 10
            "total_occurrences": len(pattern.occurrences),
            "confidence": pattern.confidence,
            "suggestion": pattern.suggestion,
            "capped": pattern.capped,
        }

    def _opportunity_to_dict(self, opportunity: RefactoringOpportunity) -> Dict[str, Any]:
        """Convert RefactoringOpportunity dataclass to serializable dictionary."""
        return {
            "opportunity_type": opportunity.opportunity_type,
            "file_path": opportunity.file_path,
            "line_range": opportunity.line_range,
            "description": opportunity.description,
            "complexity_score": opportunity.complexity_score,
            "potential_benefit": opportunity.potential_benefit,
        }

    def _quality_issue_to_dict(self, issue: CodeQualityIssue) -> Dict[str, Any]:
        """Convert CodeQualityIssue dataclass to serializable dictionary."""
        return {
            "issue_type": issue.issue_type,
            "severity": issue.severity,
            "file_path": issue.file_path,
            "line_number": issue.line_number,
            "description": issue.description,
            "suggestion": issue.suggestion,
        }


get_development_speedup_agent = lazy_singleton(DevelopmentSpeedupAgent)


async def analyze_codebase(root_path: str) -> Dict[str, Any]:
    """
    Convenience function for comprehensive codebase analysis.

    Args:
        root_path: Root directory to analyze

    Returns:
        Comprehensive analysis results
    """
    agent = get_development_speedup_agent()
    return await agent.analyze_codebase_comprehensive(root_path)


async def find_duplicates(root_path: str, min_lines: int | None = None) -> Dict[str, Any]:
    """
    Convenience function for duplicate code detection.

    Args:
        root_path: Root directory to analyze
        min_lines: Smallest duplicate block for this call

    Returns:
        Duplicate code analysis results
    """
    agent = get_development_speedup_agent()
    return await agent.find_duplicate_code(root_path, min_lines)
