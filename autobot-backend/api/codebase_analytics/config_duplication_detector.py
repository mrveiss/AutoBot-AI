# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Configuration Duplication Detector

Detects duplicate configuration values across the codebase to enforce
single-source-of-truth principle (Issue #341).

Part of EPIC #217 - Advanced Code Intelligence Methods

Issue #554: Enhanced with Vector/Redis/LLM infrastructure:
- ChromaDB for semantic config pattern matching
- Redis for caching detection results
- LLM for detecting semantically equivalent config values
"""

import ast
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.testfile_names import is_test_filename
from utils.file_categorization import SKIP_DIRS

logger = get_logger(__name__)

# Issue #554: Flag to enable semantic analysis infrastructure
SEMANTIC_ANALYSIS_AVAILABLE = False
SemanticAnalysisMixin = None

try:
    from code_intelligence.analytics_infrastructure import SemanticAnalysisMixin as _SemanticAnalysisMixin

    SemanticAnalysisMixin = _SemanticAnalysisMixin
    SEMANTIC_ANALYSIS_AVAILABLE = True
except ImportError:
    logger.debug("SemanticAnalysisMixin not available - semantic features disabled")


# Values to ignore (too generic or acceptable duplicates)
# Issue #670: Expanded ignore list to reduce false positives
IGNORE_VALUES = {
    # Boolean and None
    True,
    False,
    None,
    # Common integers that are too generic
    0,
    1,
    -1,
    # Empty strings
    "",
    " ",
    # HTTP status codes (acceptable duplicates)
    200,
    201,
    204,
    400,
    401,
    403,
    404,
    405,
    409,
    422,
    500,
    502,
    503,
}

# Issue #670: Context-specific values that are intentionally different across files
# These are values where the same number has DIFFERENT semantic meanings
CONTEXT_SPECIFIC_VALUES = {
    # Priority values (task priority != agent priority != workflow priority)
    5,  # Common default priority in different priority scales
    # Timeout values used in different contexts (connection vs request vs health)
    30,
    60,
    # Batch sizes for different operations (GPU batch != stream batch)
    100,
    # LLM provider names - each config can use different providers
    "ollama",
    "openai",
    "anthropic",
    # Status strings - will be replaced by enums gradually
    "pending",
    "active",
    "completed",
    "failed",
    "unknown",
    # Severity/priority strings - same value, different contexts
    "low",
    "medium",
    "high",
    "normal",
    "critical",
}

# Issue #670: Field names that indicate different semantic contexts
# If a value appears in fields with these prefixes, they're likely different concepts
CONTEXT_FIELD_PREFIXES = {
    "timeout",
    "priority",
    "max_",
    "min_",
    "default_",
    "batch",
    "chunk",
    "buffer",
    "cache",
}

# Source of truth directories (where constants should live)
SOURCE_DIRS = {"src/constants", "backend/constants"}


def _as_json_value(value: Any) -> Any:
    """``value`` as JSON can carry it (#24632): ``...`` is no value, anything else JSON refuses is its text."""
    if value is Ellipsis:
        return None
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):  # bytes, complex, inf, a lone surrogate, an int too long to print
        return hex(value) if isinstance(value, int) else ascii(value)
    return value


def _extract_constant_value(node: ast.AST) -> any:
    """Extract value from ast.Constant node (Issue #315: extracted)."""
    return node.value


# AST node type to value extractor mapping (Issue #315: dictionary dispatch).
# The legacy Num/Str/NameConstant node types were removed in Python 3.12;
# ast.Constant covers all literal kinds (numbers, strings, bool/None) with a
# unified ``.value`` attribute.
_AST_VALUE_EXTRACTORS = {
    ast.Constant: _extract_constant_value,
}


# Issue #554: Dynamic base class selection for semantic analysis support
_BaseClass = SemanticAnalysisMixin if SEMANTIC_ANALYSIS_AVAILABLE else object


class ConfigDuplicationDetector(_BaseClass):
    """
    Detects configuration value duplicates across codebase.

    Issue #554: Enhanced with optional Vector/Redis/LLM infrastructure:
    - use_semantic_analysis=True enables semantic config matching
    - Detects semantically equivalent but syntactically different values
    - Results cached in Redis for performance

    Usage:
        # Standard detection
        detector = ConfigDuplicationDetector(project_root)
        detector.scan_directory()
        report = detector.generate_report()

        # With semantic analysis (requires ChromaDB + Ollama)
        detector = ConfigDuplicationDetector(project_root, use_semantic_analysis=True)
        detector.scan_directory()
        report = await detector.generate_report_async()
    """

    def __init__(
        self,
        project_root: str,
        use_semantic_analysis: bool = False,
    ):
        """
        Initialize detector.

        Args:
            project_root: Root directory of the project
            use_semantic_analysis: Enable LLM-based semantic matching (Issue #554)
        """
        # Issue #554: Initialize semantic analysis infrastructure if enabled
        self.use_semantic_analysis = use_semantic_analysis and SEMANTIC_ANALYSIS_AVAILABLE

        if self.use_semantic_analysis:
            super().__init__()
            self._init_infrastructure(
                collection_name="config_pattern_vectors",
                use_llm=True,
                use_cache=True,
                redis_database="analytics",
            )

        self.project_root = Path(project_root)
        self.config_values: Dict[any, List[Tuple[str, int, str]]] = defaultdict(list)
        # What the detector actually looked at. "Found nothing" is only a claim
        # about these files, and zero of them is "did not look" (#18067).
        self.files_scanned = 0
        self.files_failed = 0

    def _should_ignore_value(self, value: any, context: str = "") -> bool:
        """
        Check if value should be ignored.

        Args:
            value: Configuration value to check
            context: Field/variable name context for smarter filtering

        Returns:
            True if value should be ignored

        Issue #670: Enhanced to consider context-specific values
        """
        if value in IGNORE_VALUES:
            return True

        # Ignore very short strings (likely not config)
        if isinstance(value, str) and len(value) <= 2:
            return True

        # Issue #670: Check if this is a context-specific value
        # These are intentionally different across files (e.g., different timeout types)
        if value in CONTEXT_SPECIFIC_VALUES:
            # Check if context suggests different semantic meaning
            context_lower = context.lower()
            for prefix in CONTEXT_FIELD_PREFIXES:
                if prefix in context_lower:
                    return True  # Different semantic context, ignore as duplicate

        return False

    def _is_source_of_truth(self, filepath: str) -> bool:
        """
        Check if file is a source of truth for configuration.

        Args:
            filepath: Path to check

        Returns:
            True if file should be considered source of truth
        """
        for source_dir in SOURCE_DIRS:
            if source_dir in filepath:
                return True
        return False

    def _extract_value(self, node: ast.AST) -> any:
        """The literal value of ``node`` as this detector hands it on, or None.

        Every value passes :func:`_as_json_value` here and nowhere else.
        """
        return _as_json_value(self._literal_value(node))

    def _literal_value(self, node: ast.AST) -> any:
        """
        Extract literal value from AST node.

        Args:
            node: AST node to extract value from

        Returns:
            Extracted value or None

        Issue #315: Refactored to use dictionary dispatch for reduced nesting.
        """
        # Try dictionary dispatch for common node types
        extractor = _AST_VALUE_EXTRACTORS.get(type(node))
        if extractor:
            return extractor(node)

        # Handle negative numbers separately
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            val = self._literal_value(node.operand)
            return -val if isinstance(val, (int, float, complex)) else None

        return None

    def _process_pydantic_field(self, node: ast.Call, filepath: str, field_name: str = "") -> None:
        """Extract config values from Pydantic Field() calls.

        Issue #670: Enhanced to pass field context for smarter filtering.
        """
        if not isinstance(node.func, ast.Name) or node.func.id != "Field":
            return
        for keyword in node.keywords:
            if keyword.arg != "default":
                continue
            value = self._extract_value(keyword.value)
            context = f"Pydantic Field {field_name}".strip()
            if value is not None and not self._should_ignore_value(value, context):
                self.config_values[value].append((filepath, node.lineno, context))

    def _is_dataclass(self, node: ast.ClassDef) -> bool:
        """Check if class has @dataclass decorator."""
        for dec in node.decorator_list:
            if isinstance(dec, ast.Name) and dec.id == "dataclass":
                return True
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name):
                if dec.func.id == "dataclass":
                    return True
        return False

    def _process_dataclass_fields(self, node: ast.ClassDef, filepath: str) -> None:
        """Extract config values from dataclass field defaults.

        Issue #670: Enhanced to pass field context for smarter filtering.
        """
        if not self._is_dataclass(node):
            return
        for item in node.body:
            if not isinstance(item, ast.AnnAssign) or item.value is None:
                continue
            value = self._extract_value(item.value)
            target_name = item.target.id if isinstance(item.target, ast.Name) else "field"
            context = f"dataclass {target_name}"
            if value is None or self._should_ignore_value(value, context):
                continue
            self.config_values[value].append((filepath, item.lineno, context))

    def analyze_file(self, filepath: str) -> None:
        """
        Analyze a single Python file for config duplicates (Issue #327 optimization).

        Args:
            filepath: Path to file to analyze

        Optimized to perform single AST walk instead of dual walks. A file that
        cannot be parsed is counted in ``files_failed`` and logged at warning:
        at DEBUG it was invisible, so a tree of unparsable files read as clean.
        """
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()

            tree = ast.parse(content)

            # Single unified AST walk (Issue #327)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    self._process_pydantic_field(node, filepath)
                elif isinstance(node, ast.ClassDef):
                    self._process_dataclass_fields(node, filepath)
            self.files_scanned += 1

        except Exception as e:
            self.files_failed += 1
            logger.warning("Could not analyze %s: %s", filepath, e)

    @staticmethod
    def _is_test_or_archive(relative: Path) -> bool:
        """Test and archive files, judged on the path RELATIVE to the scan root.

        This was ``"test" in str(py_file)`` on the ABSOLUTE path: a clone living
        under any directory with "test" in its name (or a file called
        ``latest.py``) was skipped wholesale, with no error and no count.
        """
        parts = set(relative.parts[:-1])
        return bool(parts & {"test", "tests", "archive"}) or is_test_filename(
            relative.name, include_js=False, include_conftest=False
        )

    def scan_directory(self, directory: str = None) -> None:
        """
        Scan directory for Python files and analyze them.

        Args:
            directory: Directory to scan (defaults to project root)

        Walks once and prunes ``SKIP_DIRS`` before descending. A directory that
        does not exist contributes nothing and is not counted, so the caller can
        tell it from one that was read and was clean.
        """
        dir_path = Path(directory if directory is not None else self.project_root)
        for dirpath, dirnames, filenames in os.walk(dir_path):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                full = Path(dirpath) / name
                if name.endswith(".py") and not self._is_test_or_archive(full.relative_to(dir_path)):
                    self.analyze_file(str(full))

    def _has_diverse_contexts(self, locations: List[Tuple[str, int, str]]) -> bool:
        """
        Check if locations have diverse semantic contexts (false positive indicator).

        Issue #670: If the same value appears in very different field contexts,
        it's likely intentionally different (e.g., timeout vs batch_size both = 30).

        Returns:
            True if contexts are too diverse (should be filtered as false positive)
        """
        if len(locations) < 2:
            return False

        # Extract field names from contexts
        contexts = [loc[2].lower() for loc in locations]

        # Check for diverse prefixes
        prefixes_found = set()
        for ctx in contexts:
            for prefix in CONTEXT_FIELD_PREFIXES:
                if prefix in ctx:
                    prefixes_found.add(prefix)

        # If we found 3+ different prefix types, it's likely different concepts
        return len(prefixes_found) >= 3

    def find_duplicates(self) -> Dict[any, List[Dict]]:
        """
        Find configuration values that appear in multiple files.

        Returns:
            Dict mapping values to their occurrences with metadata

        Issue #670: Enhanced to filter out false positives from diverse contexts.
        """
        duplicates = {}

        for value, locations in self.config_values.items():
            if len(locations) > 1:
                # Issue #670: Skip if value appears in too many different contexts
                # This indicates it's likely different concepts with same value
                if value in CONTEXT_SPECIFIC_VALUES and self._has_diverse_contexts(locations):
                    continue

                # Check if any location is a source of truth
                source_locations = [loc for loc in locations if self._is_source_of_truth(loc[0])]
                duplicate_locations = [loc for loc in locations if not self._is_source_of_truth(loc[0])]

                if duplicate_locations:  # Only report if there are actual duplicates
                    duplicates[value] = {
                        "value": value,
                        "count": len(locations),
                        "sources": [
                            {
                                "file": loc[0],
                                "line": loc[1],
                                "context": loc[2],
                                "is_source": True,
                            }
                            for loc in source_locations
                        ],
                        "duplicates": [
                            {
                                "file": loc[0],
                                "line": loc[1],
                                "context": loc[2],
                                "is_source": False,
                            }
                            for loc in duplicate_locations
                        ],
                    }

        return duplicates

    def generate_report(self) -> str:
        """
        Generate a human-readable report of config duplicates.

        Returns:
            Formatted report string
        """
        duplicates = self.find_duplicates()

        if not duplicates:
            if self.files_scanned == 0:
                return "⚠️ Nothing was scanned: no Python files were read, so no claim is made about duplicates."
            return f"✅ No configuration duplicates found in {self.files_scanned} files scanned."

        report = ["Configuration Duplication Report", "=" * 60, ""]

        # Sort by number of duplicates (most problematic first)
        sorted_dups = sorted(duplicates.items(), key=lambda x: len(x[1]["duplicates"]), reverse=True)

        for value, data in sorted_dups:
            report.append(f"\nValue: {repr(value)} ({len(data['duplicates'])} duplicates)")

            # Show sources of truth
            if data["sources"]:
                report.append("  ✅ SOURCE OF TRUTH:")
                for source in data["sources"]:
                    report.append(f"     - {source['file']}:{source['line']} ({source['context']})")

            # Show duplicates
            report.append("  ❌ DUPLICATES:")
            for dup in data["duplicates"]:
                report.append(f"     - {dup['file']}:{dup['line']} ({dup['context']})")

        report.append(f"\n\nTotal: {len(duplicates)} configuration values with duplicates")
        return "\n".join(report)

    # Issue #554: Async methods for semantic analysis
    async def find_duplicates_async(self) -> Dict[str, any]:
        """
        Find duplicates with optional caching.

        Issue #554: Async version with Redis caching support.
        """
        if self.use_semantic_analysis:
            cache_key = f"config_dups:{hash(str(self.project_root))}"
            cached = await self._get_cached_result(cache_key, prefix="config_detector")
            if cached:
                return cached

        result = self.find_duplicates()

        if self.use_semantic_analysis:
            await self._cache_result(cache_key, result, prefix="config_detector", ttl=1800)

        return result

    def get_infrastructure_metrics(self) -> Dict[str, Any]:
        """Get infrastructure metrics for monitoring (Issue #554)."""
        if self.use_semantic_analysis:
            return self._get_infrastructure_metrics()
        return {}


def detect_config_duplicates(project_root: str) -> Dict[str, any]:
    """
    Main entry point for config duplication detection.

    Args:
        project_root: Root directory of project

    Returns:
        Dict with detection results and report
    """
    detector = ConfigDuplicationDetector(project_root)

    # The legacy layout names its config directories. A project without them
    # (AutoBot's own is ``autobot-backend/``, ``autobot_shared/``) used to scan
    # two directories that did not exist and report "no duplicates" in 0.7s
    # (#18067); it is scanned from its root instead.
    legacy = [d for d in (os.path.join(project_root, "src"), os.path.join(project_root, "backend")) if os.path.isdir(d)]
    scanned = legacy or [project_root]
    for directory in scanned:
        detector.scan_directory(directory)

    duplicates = detector.find_duplicates()
    report = detector.generate_report()

    return {
        "duplicates_found": len(duplicates),
        "duplicates": duplicates,
        "report": report,
        "files_scanned": detector.files_scanned,
        "files_failed": detector.files_failed,
        "scanned_directories": scanned,
        "scope": "Pydantic Field(default=...) and @dataclass field defaults in Python files only",
    }


if __name__ == "__main__":
    # Test the detector
    import sys

    project_root = sys.argv[1] if len(sys.argv) > 1 else config.base_dir
    result = detect_config_duplicates(project_root)

    logger.info(result["report"])
    logger.info(f"\nFound {result['duplicates_found']} configuration values with duplicates")
