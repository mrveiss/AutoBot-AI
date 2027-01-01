# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tree-wide part of a cross-language analysis: which files there are and what patterns they hold.

Pure-Python path matching, ``ast`` and ``re`` over thousands of files, so the detector runs it in the shared
code-analysis process (``process_offload.run_isolated``): a thread of the API process would hold its GIL.
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from code_intelligence.python_files import discover_files

from .extractors import BasePatternExtractor, PythonPatternExtractor, TypeScriptPatternExtractor

logger = get_logger(__name__)


@dataclass
class CrossLanguageScanResult:
    """What one scan found: file counts per language and the extracted patterns."""

    python_files: int
    typescript_files: int
    vue_files: int
    python_patterns: List[Dict[str, Any]]
    typescript_patterns: List[Dict[str, Any]]
    vue_patterns: List[Dict[str, Any]]
    timed_out: bool = False  # the deadline passed: the patterns are partial


class CrossLanguageScan:
    """Collects a project's Python, TypeScript and Vue files and extracts their patterns."""

    def __init__(self, project_root: str, pattern_cap: int) -> None:
        self.project_root = Path(project_root)
        self.pattern_cap = pattern_cap
        self._deadline: float | None = None
        self._timed_out = False

    def _past_deadline(self) -> bool:
        self._timed_out = self._timed_out or (self._deadline is not None and time.time() >= self._deadline)
        return self._timed_out

    def collect_files(self) -> Tuple[List[Path], List[Path], List[Path]]:
        """Collect files to analyze by language.

        Issue #2655: AutoBot uses 'autobot-backend/' at the project root; the legacy 'backend/' and
        'src/' paths are searched for other project layouts.
        """
        python_files: List[Path] = []
        typescript_files: List[Path] = []
        vue_files: List[Path] = []
        frontend_dir = self.project_root / "autobot-frontend" / "src"

        for name in ("autobot-backend", "backend", "src"):
            search_dir = self.project_root / name
            if search_dir.exists():
                python_files.extend(discover_files(search_dir, ("*.py",)))

        if frontend_dir.exists():
            typescript_files.extend(discover_files(frontend_dir, ("*.ts", "*.tsx", "*.js", "*.jsx")))
            vue_files.extend(discover_files(frontend_dir, ("*.vue",)))

        return python_files, typescript_files, vue_files

    def _extract(self, extractor: BasePatternExtractor, files: List[Path], cap: int, label: str) -> List[Dict]:
        """Patterns of one language, stopping at *cap* (#1217: prevents OOM)."""
        patterns: List[Dict] = []
        for file_path in files:
            if self._past_deadline():
                break
            if len(patterns) >= cap:
                logger.info("%s pattern cap reached (%d), skipping remaining files", label, cap)
                break
            try:
                patterns.extend(extractor.extract_patterns(file_path))
            except Exception as e:
                logger.warning("Failed to extract patterns from %s: %s", file_path, e)
        return patterns

    def scan(self, deadline: float | None = None) -> CrossLanguageScanResult:
        """Collect the files and extract every language's patterns.

        *deadline* (``time.time()``) is checked between files, so a scan nobody waits for frees its worker.
        It is reported, not raised: an exception would shut the shared pool down under other scans.
        """
        self._deadline, self._timed_out = deadline, False
        python_files, typescript_files, vue_files = self.collect_files()
        typescript = TypeScriptPatternExtractor()
        python_patterns = self._extract(PythonPatternExtractor(), python_files, self.pattern_cap, "Python")
        typescript_patterns = self._extract(typescript, typescript_files, self.pattern_cap, "TypeScript")
        # Vue shares the cap with TypeScript (same language family)
        vue_cap = max(self.pattern_cap - len(typescript_patterns), 0)
        vue_patterns = self._extract(typescript, vue_files, vue_cap, "Vue")
        return CrossLanguageScanResult(
            len(python_files),
            len(typescript_files),
            len(vue_files),
            python_patterns,
            typescript_patterns,
            vue_patterns,
            self._timed_out,
        )
