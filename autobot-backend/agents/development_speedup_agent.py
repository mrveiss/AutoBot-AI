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
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

import aiofiles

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
    PatternScan,
    ScanPattern,
    index_failed,
    scan_patterns,
)
from api.source_scope import analysis_scope
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.security.path_validator import stays_in_root
from autobot_shared.singleton_factory import lazy_singleton

logger = get_logger(__name__)

# Issue #380: Module-level tuple for import statement prefixes
_IMPORT_PREFIXES = ("import ", "from ")


@dataclass
class DuplicateCode:
    """Represents duplicate code found in the codebase"""

    content: str
    locations: List[Tuple[str, int]]  # (file_path, line_number)
    similarity_score: float
    size_lines: int
    hash_signature: str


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
        await asyncio.to_thread(self.redis_client.setex, cache_key, self.cache_ttl, json.dumps(report))

    async def _scan_root(self, root_path: str, patterns: Dict[str, ScanPattern]) -> PatternScan:
        """Index ``root_path`` alone, then match; this tool has no code source (#20402).

        A root that cannot be indexed raises, so it never reads as "nothing found" (#24409).
        """
        scope = analysis_scope(root_path)
        result = await self.npu_code_search.index_codebase(root_path, force_reindex=False, source_id=scope)
        if not os.path.isdir(root_path) or index_failed(result):
            raise CodeIndexError("The code index could not be built")
        return await scan_patterns(self.npu_code_search, scope, patterns)

    async def analyze_codebase_comprehensive(self, root_path: str) -> Dict[str, Any]:
        """Perform comprehensive codebase analysis (Issue #398: refactored)."""
        self.logger.info("Starting comprehensive codebase analysis: %s", root_path)

        analysis_tasks = [
            self.find_duplicate_code(root_path),
            self.identify_code_patterns(root_path),
            self.analyze_imports_and_dependencies(root_path),
            self.detect_dead_code(root_path),
            self.find_refactoring_opportunities(root_path),
            self.analyze_code_quality_consistency(root_path),
        ]

        results = await asyncio.gather(*analysis_tasks)  # a failed section fails the analysis (#24409)
        report = self._build_analysis_report(root_path, results)
        report["recommendations"] = self._generate_recommendations(report)
        await self._cache_analysis_report(root_path, report)

        return report

    def _analyze_block_duplicates(
        self, content: str, file_path: str, file_hashes: Dict[str, list], min_lines: int
    ) -> None:
        """Analyze file content for duplicate code blocks (Issue #334 - extracted helper)."""
        lines = content.splitlines()
        for i in range(len(lines) - min_lines + 1):
            block = "\n".join(lines[i : i + min_lines])
            block_normalized = self._normalize_code(block)

            if len(block_normalized.strip()) <= 50:  # Skip trivial blocks
                continue

            block_hash = hashlib.sha256(block_normalized.encode()).hexdigest()
            file_hashes[block_hash].append((file_path, i + 1, block))

    def _analyze_function_duplicates(self, content: str, file_path: str, function_hashes: Dict[str, list]) -> None:
        """Analyze AST for duplicate functions (Issue #334 - extracted helper)."""
        try:
            tree = ast.parse(content)
        except SyntaxError as e:
            self.logger.debug("Skipping file with syntax error: %s", e)
            return

        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            func_source = ast.get_source_segment(content, node)
            if not func_source:
                continue
            func_normalized = self._normalize_code(func_source)
            func_hash = hashlib.sha256(func_normalized.encode()).hexdigest()
            function_hashes[func_hash].append((file_path, node.lineno, func_source, node.name))

    def _process_block_duplicates(self, file_hashes: Dict[str, list]) -> List["DuplicateCode"]:
        """Process file-level duplicate hashes into results (Issue #334 - extracted helper)."""
        duplicates = []
        for block_hash, locations in file_hashes.items():
            if len(locations) <= 1:
                continue
            content = locations[0][2]
            duplicate = DuplicateCode(
                content=content,
                locations=[(loc[0], loc[1]) for loc in locations],
                similarity_score=1.0,  # Exact match
                size_lines=len(content.splitlines()),
                hash_signature=block_hash,
            )
            duplicates.append(duplicate)
        return duplicates

    def _process_function_duplicates(self, function_hashes: Dict[str, list]) -> List["DuplicateCode"]:
        """Process function-level duplicate hashes into results (Issue #334 - extracted helper)."""
        function_duplicates = []
        for func_hash, locations in function_hashes.items():
            if len(locations) <= 1:
                continue
            content = locations[0][2]
            func_names = [loc[3] for loc in locations]
            duplicate = DuplicateCode(
                content=content,
                locations=[(loc[0], loc[1]) for loc in locations],
                similarity_score=1.0,
                size_lines=len(content.splitlines()),
                hash_signature=f"func_{func_hash}",
            )
            duplicate.function_names = func_names
            function_duplicates.append(duplicate)
        return function_duplicates

    async def find_duplicate_code(self, root_path: str, min_lines: int | None = None) -> Dict[str, Any]:
        """Find duplicate code blocks by content hashing; ``min_lines`` is this call's block size."""
        self.logger.info("Analyzing duplicate code...")

        file_hashes = defaultdict(list)
        function_hashes = defaultdict(list)

        # Get all Python files for detailed analysis
        python_files = await self._get_files_by_extension(root_path, [".py"])

        for file_path in python_files:
            try:
                async with aiofiles.open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = await f.read()

                block = min_lines or self.min_duplicate_lines
                self._analyze_block_duplicates(content, file_path, file_hashes, block)
                self._analyze_function_duplicates(content, file_path, function_hashes)

            except OSError as e:
                self.logger.debug("Failed to read file %s: %s", file_path, e)
            except Exception as e:
                self.logger.error("Error analyzing %s: %s", file_path, e)

        duplicates = self._process_block_duplicates(file_hashes)
        function_duplicates = self._process_function_duplicates(function_hashes)

        return {
            "total_duplicates": len(duplicates) + len(function_duplicates),
            "code_block_duplicates": [self._duplicate_to_dict(d) for d in duplicates],
            "function_duplicates": [self._duplicate_to_dict(d) for d in function_duplicates],
            "potential_savings": {
                "lines_of_code": sum(d.size_lines * (len(d.locations) - 1) for d in duplicates + function_duplicates),
                "estimated_files_affected": len(
                    set(loc[0] for d in duplicates + function_duplicates for loc in d.locations)
                ),
            },
        }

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

    async def _check_unused_import(self, result) -> Dict[str, Any] | None:
        """Check if import is unused (Issue #334 - extracted helper)."""
        import_line = result.content.strip()
        if not import_line.startswith("import "):
            return None
        module = import_line.split()[1].split(".")[0]
        try:
            async with aiofiles.open(result.file_path, "r", encoding="utf-8", errors="ignore") as f:
                file_content = await f.read()
            if file_content.count(module) == 1:
                return {
                    "file": result.file_path,
                    "line": result.line_number,
                    "import": import_line,
                }
        except OSError as e:
            self.logger.debug("Failed to read file %s: %s", result.file_path, e)
        except Exception:
            self.logger.debug("Suppressed exception in try block", exc_info=True)
        return None

    async def analyze_imports_and_dependencies(self, root_path: str) -> Dict[str, Any]:
        """Analyze import patterns and suggest optimizations"""
        self.logger.info("Analyzing imports and dependencies...")

        scan = await self._scan_root(root_path, {"imports": IMPORT_LINE})
        import_results = scan.hits["imports"]
        import_stats = self._count_import_modules(import_results)

        unused_imports = []
        for result in import_results:
            unused = await self._check_unused_import(result)
            if unused:
                unused_imports.append(unused)

        return {
            "import_statistics": dict(import_stats),
            "most_used_modules": sorted(import_stats.items(), key=lambda x: x[1], reverse=True)[:10],
            "potential_unused_imports": unused_imports[:20],
            "total_potential_unused_imports": len(unused_imports),
            "capped": bool(scan.capped),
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

        return {"potential_dead_code": indicators, "total_issues": len(indicators), "capped": bool(scan.capped)}

    async def find_refactoring_opportunities(self, root_path: str) -> Dict[str, Any]:
        """Identify refactoring opportunities to improve code quality"""
        self.logger.info("Finding refactoring opportunities...")

        long_functions, files_left_out = await self._find_long_functions(root_path)
        conditions, conditions_capped = await self._find_complex_conditions(root_path)
        opportunities = long_functions + conditions

        return {
            "refactoring_opportunities": [self._opportunity_to_dict(o) for o in opportunities],
            "total_opportunities": len(opportunities),
            "high_priority": len([o for o in opportunities if o.complexity_score > 8]),
            "capped": files_left_out or conditions_capped,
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

    def _normalize_code(self, code: str) -> str:
        """Normalize code for comparison by removing comments and extra whitespace"""
        # Remove comments
        code = re.sub(r"#.*$", "", code, flags=re.MULTILINE)
        # Normalize whitespace
        code = re.sub(r"\s+", " ", code)
        return code.strip()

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

    async def _find_long_functions(self, root_path: str) -> Tuple[List[RefactoringOpportunity], bool]:
        """Long functions in the first 20 Python files, and whether any file was left out."""
        opportunities = []
        python_files = await self._get_files_by_extension(root_path, [".py"])

        for file_path in python_files[:20]:  # Limit to prevent timeout
            try:
                async with aiofiles.open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = await f.read()

                opportunities.extend(self._analyze_file_for_long_functions(content, file_path))

            except OSError as e:
                self.logger.debug("Failed to read file %s: %s", file_path, e)
            except Exception:
                self.logger.debug("Suppressed exception in try block", exc_info=True)

        return opportunities, len(python_files) > 20

    async def _find_complex_conditions(self, root_path: str) -> Tuple[List[RefactoringOpportunity], bool]:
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
        return opportunities, bool(scan.capped)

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
    def _duplicate_to_dict(self, duplicate: DuplicateCode) -> Dict[str, Any]:
        """Convert DuplicateCode dataclass to serializable dictionary."""
        return {
            "content_preview": (duplicate.content[:200] + "..." if len(duplicate.content) > 200 else duplicate.content),
            "locations": duplicate.locations,
            "similarity_score": duplicate.similarity_score,
            "size_lines": duplicate.size_lines,
            "hash_signature": duplicate.hash_signature,
        }

    def _pattern_to_dict(self, pattern: SpeedupCodePattern) -> Dict[str, Any]:
        """Convert SpeedupCodePattern dataclass to serializable dictionary."""
        return {
            "pattern_type": pattern.pattern_type,
            "description": pattern.description,
            "occurrences": pattern.occurrences[:10],  # Limit to first 10
            "total_occurrences": len(pattern.occurrences),
            "confidence": pattern.confidence,
            "suggestion": pattern.suggestion,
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
